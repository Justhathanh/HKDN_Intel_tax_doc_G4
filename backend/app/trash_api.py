from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import DateTime as SqlDateTime
from sqlalchemy import Integer, String, and_, delete, false, func, literal, or_, select, union_all
from sqlalchemy.orm import Session

from . import audit
from .audit import add_audit, log_audit
from .auth import User, current_user
from .authz import DOCUMENT_UPLOAD, USER_MANAGE, batch_for, engagement_permissions, require_system
from .db import get_db
from .errors import ApiError
from .models import (
    Batch,
    PasswordResetRequest,
    Submission,
    SystemNotification,
    UserAccount,
    UserCredential,
    UserEngagementRole,
    UserSystemRole,
)
from .schemas import TrashList
from .system_audit import add_system_audit, commit_system_audit, notify_active_admins

router = APIRouter(tags=["trash"])


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _trash_scope(user: User):
    scopes = [
        and_(
            Batch.client_id == client_id,
            Batch.engagement_id == engagement_id,
            Submission.actor == user.name,
        )
        for (client_id, engagement_id) in user.engagement_roles
        if DOCUMENT_UPLOAD in engagement_permissions(user, client_id, engagement_id)
    ]
    return or_(*scopes) if scopes else false()


@router.get("/trash", response_model=TrashList)
def list_trash(
    response: Response,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    submissions = (
        select(Submission)
        .with_only_columns(
            literal("submission").label("item_type"),
            Submission.id.label("id"),
            Submission.file_name.label("file_name"),
            Submission.batch_id.label("batch_id"),
            Submission.size.label("size"),
            Submission.reason.label("reason"),
            Submission.deleted_by.label("deleted_by"),
            Submission.deleted_at.label("deleted_at"),
            Submission.received_at.label("received_at"),
            literal(None, type_=String()).label("user_id"),
            literal(None, type_=String()).label("display_name"),
            literal(None, type_=String()).label("email"),
            Submission.client_id.label("client_id"),
        )
        .join(Batch, Batch.id == Submission.batch_id)
        .where(Submission.deleted_at.is_not(None))
    )
    if not user.is_admin:
        submissions = submissions.where(Submission.deleted_by == user.name, _trash_scope(user))
        statement = submissions.subquery()
    else:
        accounts = select(
            literal("user_account").label("item_type"),
            UserAccount.user_id.label("id"),
            literal(None, type_=String()).label("file_name"),
            literal(None, type_=String()).label("batch_id"),
            literal(None, type_=Integer()).label("size"),
            literal(None, type_=String()).label("reason"),
            UserAccount.deleted_by.label("deleted_by"),
            UserAccount.deleted_at.label("deleted_at"),
            literal(None, type_=SqlDateTime(timezone=True)).label("received_at"),
            UserAccount.user_id.label("user_id"),
            UserAccount.display_name.label("display_name"),
            UserAccount.email.label("email"),
            literal(None, type_=String()).label("client_id"),
        ).where(UserAccount.deleted_at.is_not(None))
        statement = union_all(submissions, accounts).subquery()

    total = db.scalar(select(func.count()).select_from(statement)) or 0
    rows = db.execute(
        select(statement)
        .order_by(statement.c.deleted_at.desc(), statement.c.id)
        .limit(limit)
        .offset(offset)
    ).all()

    correlation_id = audit.correlation()
    items = []
    for row in rows:
        if row.item_type == "submission":
            audit.record(
                db,
                client_id=row.client_id,
                actor=user.name,
                cid=correlation_id,
                action="trash_accessed",
                entity_type="submission",
                entity_id=row.id,
                batch_id=row.batch_id,
            )
            items.append({
                "id": row.id,
                "item_type": row.item_type,
                "file_name": row.file_name,
                "batch_id": row.batch_id,
                "size": row.size,
                "reason": row.reason,
                "deleted_by": row.deleted_by,
                "deleted_at": _iso(row.deleted_at),
                "received_at": _iso(row.received_at),
            })
        else:
            add_system_audit(
                db, actor=user.name, target=row.user_id, action="user_trash_accessed"
            )
            items.append({
                "id": row.id,
                "item_type": row.item_type,
                "deleted_by": row.deleted_by,
                "deleted_at": _iso(row.deleted_at),
                "user_id": row.user_id,
                "display_name": row.display_name,
                "email": row.email,
            })

    db.commit()
    response.headers["X-Correlation-ID"] = correlation_id
    return TrashList(total=total, limit=limit, offset=offset, items=items)


@router.post("/trash/submissions/{submission_id}/restore", status_code=204)
def restore_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    submission = db.get(Submission, submission_id)
    if submission is None or submission.deleted_at is None:
        raise ApiError("not_found")

    if not user.is_admin:
        if submission.deleted_by != user.name or submission.actor != user.name:
            raise ApiError("not_found")
        try:
            batch_for(db, user, submission.batch_id, DOCUMENT_UPLOAD)
        except ApiError:
            raise ApiError("not_found") from None

    correlation_id = add_audit(
        db,
        client_id=submission.client_id,
        entity_type="submission",
        entity_id=submission.id,
        action="submission_restored",
        actor=user.name,
        data={"batch_id": submission.batch_id},
    )
    submission.deleted_at = None
    submission.deleted_by = None
    if user.is_admin:
        notify_active_admins(
            db,
            notification_type="submission_restored",
            title="Đã khôi phục hồ sơ",
            message=f"Đã khôi phục hồ sơ tiếp nhận {submission_id}.",
        )
    db.commit()
    log_audit(
        action="submission_restored",
        outcome="success",
        entity_type="submission",
        entity_id=submission.id,
        correlation_id=correlation_id,
    )
    return Response(status_code=204)


@router.delete("/trash/submissions/{submission_id}/permanent", status_code=204)
def permanently_delete_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, USER_MANAGE)
    submission = db.get(Submission, submission_id)
    if submission is None or submission.deleted_at is None:
        raise ApiError("not_found")

    correlation_id = add_audit(
        db,
        client_id=submission.client_id,
        entity_type="submission",
        entity_id=submission.id,
        action="submission_permanently_deleted",
        actor=user.name,
        data={"batch_id": submission.batch_id, "reason_code": submission.reason},
    )
    db.delete(submission)
    notify_active_admins(
        db,
        notification_type="submission_permanently_deleted",
        title="Đã xóa vĩnh viễn hồ sơ",
        message=f"Đã xóa vĩnh viễn hồ sơ tiếp nhận {submission_id}.",
    )
    db.commit()
    log_audit(
        action="submission_permanently_deleted",
        outcome="success",
        entity_type="submission",
        entity_id=submission_id,
        correlation_id=correlation_id,
    )
    return Response(status_code=204)


@router.post("/trash/users/{user_id}/restore", status_code=204)
def restore_user_account(
    user_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, USER_MANAGE)
    account = db.get(UserAccount, user_id, with_for_update=True)
    if account is None or account.deleted_at is None:
        raise ApiError("not_found")

    now = datetime.now(timezone.utc)
    restored_active = bool(account.deleted_was_active)
    account.is_active = restored_active
    account.deleted_at = None
    account.deleted_by = None
    account.deleted_was_active = None
    account.token_version += 1
    account.oidc_invalid_before = int(now.timestamp())
    notify_active_admins(
        db,
        notification_type="user_restored",
        title="Đã khôi phục tài khoản",
        message=f"Đã khôi phục tài khoản {user_id}.",
    )
    correlation_id = commit_system_audit(
        db,
        actor=user.name,
        target=user_id,
        action="user_restored",
        is_active=restored_active,
    )
    return Response(status_code=204, headers={"X-Correlation-ID": correlation_id})


@router.delete("/trash/users/{user_id}/permanent", status_code=204)
def permanently_delete_user_account(
    user_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, USER_MANAGE)
    account = db.get(UserAccount, user_id, with_for_update=True)
    if account is None or account.deleted_at is None:
        raise ApiError("not_found")
    if db.scalar(select(UserSystemRole.id).where(
        UserSystemRole.user_id == user_id,
        UserSystemRole.revoked_at.is_(None),
    )) is not None:
        raise ApiError("forbidden")

    correlation_id = add_system_audit(
        db, actor=user.name, target=user_id, action="user_permanently_deleted"
    )
    notify_active_admins(
        db,
        notification_type="user_permanently_deleted",
        title="Đã xóa vĩnh viễn tài khoản",
        message=f"Đã xóa vĩnh viễn tài khoản {user_id} khỏi hệ thống.",
    )
    db.execute(delete(PasswordResetRequest).where(PasswordResetRequest.user_id == user_id))
    db.execute(delete(SystemNotification).where(SystemNotification.recipient_user_id == user_id))
    db.execute(delete(UserCredential).where(UserCredential.user_id == user_id))
    db.execute(delete(UserEngagementRole).where(UserEngagementRole.user_id == user_id))
    db.execute(delete(UserSystemRole).where(UserSystemRole.user_id == user_id))
    db.delete(account)
    db.commit()
    log_audit(
        action="user_permanently_deleted",
        outcome="success",
        entity_type="user_account",
        entity_id="-",
        correlation_id=correlation_id,
    )
    return Response(status_code=204, headers={"X-Correlation-ID": correlation_id})
