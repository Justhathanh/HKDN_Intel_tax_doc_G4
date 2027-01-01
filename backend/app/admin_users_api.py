"""G4T-107 user lifecycle. Enterprise role policy stays in authz.py."""
import os
import re
from collections import defaultdict
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Response
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import func, select, union, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, load_only

from .audit import add_audit, log_audit
from .auth import User, current_user
from .authz import ROLE_PERMISSIONS, SYSTEM_PERMISSIONS, USER_MANAGE, require_system
from .db import get_db
from .domain_models import SystemAuditLog
from .errors import ApiError
from .models import (
    Engagement,
    SystemNotification,
    UserAccount,
    UserCredential,
    UserEngagementRole,
    UserSystemRole,
)
from .passwords import active_lock_until, hash_password
from .system_audit import add_system_audit, commit_system_audit, notify_active_admins


class SafeAdminRoute(APIRoute):
    """Validation responses never reflect submitted passwords or unknown payload values."""
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            try:
                return await original(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"error_code": "invalid_account",
                                                             "message": "Thông tin tài khoản không hợp lệ."})
        return handler


class SystemAuditOut(BaseModel):
    id: str
    actor: str
    target_user_id: str | None
    action: str
    outcome: str
    correlation_id: str | None
    details: dict | None
    created_at: datetime


class SystemNotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    notification_type: str
    title: str
    message: str
    created_at: datetime
    read_at: datetime | None


class SystemNotificationsOut(BaseModel):
    items: list[SystemNotificationOut]
    unread_count: int


class AccountValidationError(BaseModel):
    error_code: str
    message: str


router = APIRouter(prefix="/admin", tags=["admin"], route_class=SafeAdminRoute,
                   responses={422: {"model": AccountValidationError}})
USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\Z")
EMAIL_ADDRESS = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+\Z")


@router.get("/notifications/count")
def get_notification_count(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, USER_MANAGE)
    count = db.scalar(
        select(func.count()).select_from(SystemNotification).where(
            SystemNotification.recipient_user_id == user.name,
            SystemNotification.read_at.is_(None),
        )
    ) or 0
    return {"unread_count": count}


@router.get("/notifications", response_model=SystemNotificationsOut)
def list_notifications(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, USER_MANAGE)
    unread_count = db.scalar(
        select(func.count()).select_from(SystemNotification).where(
            SystemNotification.recipient_user_id == user.name,
            SystemNotification.read_at.is_(None),
        )
    ) or 0
    items = db.scalars(
        select(SystemNotification)
        .where(SystemNotification.recipient_user_id == user.name)
        .order_by(SystemNotification.created_at.desc())
        .limit(50)
    ).all()
    return SystemNotificationsOut(items=items, unread_count=unread_count)


@router.post("/notifications/read-all")
def mark_notifications_read(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, USER_MANAGE)
    db.execute(
        update(SystemNotification)
        .where(
            SystemNotification.recipient_user_id == user.name,
            SystemNotification.read_at.is_(None),
        )
        .values(read_at=datetime.now(timezone.utc))
    )
    db.commit()
    return {"unread_count": 0}


def _known_ids():
    """All identities known to the account and authorization system."""
    return union(
        select(UserAccount.user_id.label("user_id")),
        select(UserCredential.user_id),
        select(UserEngagementRole.user_id),
        select(UserSystemRole.user_id),
    ).subquery("known_user_ids")


def _known(db: Session, uid: str) -> bool:
    ids = _known_ids()
    return db.scalar(
        select(ids.c.user_id).where(ids.c.user_id == uid).limit(1)
    ) is not None


def _deny(db: Session, actor: str, target: str, action: str, code: str):
    outcome = "conflict" if code in {"user_exists", "conflict"} else "denied"
    correlation_id = commit_system_audit(
        db, actor=actor, target=target, action=action,
        outcome=outcome, error_code=code,
    )
    exc = ApiError(code)
    exc.correlation_id = correlation_id
    raise exc


def _require(db: Session, user: User, action: str):
    try:
        require_system(user, USER_MANAGE)
    except ApiError as exc:
        _deny(db, user.name, "-", action, exc.code)




class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1, max_length=128)
    display_name: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=320)
    password: SecretStr | None = None
    client_id: str | None = Field(default=None, min_length=1, max_length=36)
    engagement_id: str | None = Field(default=None, min_length=1, max_length=64)
    role: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def validate_initial_role_scope(self):
        assignment = (self.client_id, self.engagement_id, self.role)
        if any(value is not None for value in assignment) and not all(value is not None for value in assignment):
            raise ValueError("A role requires a client and engagement scope.")
        return self

class AccountRoleOut(BaseModel):
    id: int
    client_id: str
    engagement_id: str
    role: str
    permissions: list[str]


class AdminUsersOut(BaseModel):
    items: list["AdminUserOut"]
    total: int
    auth_mode: str
    role_permissions: dict[str, list[str]]
    system_role_permissions: dict[str, list[str]]


class AdminUserOut(BaseModel):
    user_id: str
    display_name: str | None
    email: str | None
    is_active: bool
    locked_until: datetime | None = None
    login_type: str
    system_roles: list[str]
    system_permissions: list[str]
    engagement_roles: list[AccountRoleOut]


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=320)


class UserStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_active: bool


def _account_json(uid, account, credential, roles, system_roles):
    active = (account is None or account.is_active) and (credential is None or credential.is_active)
    return dict(
        user_id=uid,
        display_name=account.display_name if account else None,
        email=account.email if account else None,
        is_active=active,
        locked_until=active_lock_until(credential.locked_until) if credential else None,
        login_type="password" if credential else "external_or_unprovisioned",
        system_roles=system_roles,
        system_permissions=sorted({
            p for r in system_roles for p in SYSTEM_PERMISSIONS.get(r, ())
        }),
        engagement_roles=[
            dict(
                id=r.id,
                client_id=r.client_id,
                engagement_id=r.engagement_id,
                role=r.role,
                permissions=sorted(ROLE_PERMISSIONS.get(r.role, ()))
            )
            for r in roles
        ],
    )

def _outputs(db: Session, uids: list[str]) -> list[dict]:
    """Bulk load page metadata; never load password hashes to build the list."""
    if not uids:
        return []
    accounts = {a.user_id: a for a in db.scalars(
        select(UserAccount).where(UserAccount.user_id.in_(uids))
    )}
    credentials = {c.user_id: c for c in db.scalars(
        select(UserCredential).options(load_only(
            UserCredential.user_id, UserCredential.is_active, UserCredential.locked_until
        )).where(UserCredential.user_id.in_(uids))
    )}
    roles = defaultdict(list)
    for grant in db.scalars(select(UserEngagementRole).where(
        UserEngagementRole.user_id.in_(uids), UserEngagementRole.revoked_at.is_(None)
    ).order_by(UserEngagementRole.id)):
        roles[grant.user_id].append(grant)
    system = defaultdict(list)
    for uid, role in db.execute(select(UserSystemRole.user_id, UserSystemRole.role).where(
        UserSystemRole.user_id.in_(uids), UserSystemRole.revoked_at.is_(None)
    ).order_by(UserSystemRole.user_id, UserSystemRole.role)):
        system[uid].append(role)
    return [_account_json(uid, accounts.get(uid), credentials.get(uid), roles[uid], system[uid])
            for uid in uids]


def _clean_email(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    normalized = value.strip().lower()
    if len(normalized) > 320 or not EMAIL_ADDRESS.fullmatch(normalized):
        raise ValueError("invalid email")
    return normalized


def _output(db, uid):
    return _outputs(db, [uid])[0]


@router.get("/users", response_model=AdminUsersOut)
def list_users(db: Session = Depends(get_db), user: User = Depends(current_user),
               limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
    require_system(user, USER_MANAGE)
    ids = _known_ids()
    deleted_ids = select(UserAccount.user_id).where(UserAccount.deleted_at.is_not(None))
    visible_ids = select(ids.c.user_id).where(ids.c.user_id.not_in(deleted_ids)).subquery()
    total = db.scalar(select(func.count()).select_from(visible_ids))
    selected = db.scalars(
        select(visible_ids.c.user_id).order_by(visible_ids.c.user_id).limit(limit).offset(offset)
    ).all()
    return {"items": _outputs(db, selected), "total": total,
            "auth_mode": "oidc" if os.getenv("AUTH_JWKS_URL") else "password",
            "role_permissions": {r: sorted(p) for r, p in ROLE_PERMISSIONS.items()},
            "system_role_permissions": {r: sorted(p) for r, p in SYSTEM_PERMISSIONS.items()}}


@router.post("/users", status_code=201, response_model=AdminUserOut)
def create_user(body: UserCreate, response: Response, db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    action = "user_created"
    _require(db, user, action)

    raw_uid = body.user_id.strip()
    if not USERNAME.fullmatch(raw_uid) or raw_uid != body.user_id:
        _deny(db, user.name, "-", action, "invalid_account")
    uid = raw_uid.lower()
    # Local initial credentials are temporary. OIDC credentials remain IdP-managed.
    oidc = bool(os.getenv("AUTH_JWKS_URL"))
    if oidc and body.password is not None:
        _deny(db, user.name, uid, action, "credential_operator_only")
    hashed = None
    if body.password is not None:
        try:
            hashed = hash_password(body.password.get_secret_value())
        except ValueError:
            _deny(db, user.name, "-", action, "invalid_account")
    # Preserve existing principal IDs exactly, but do not introduce a case-only alias.
    ids = _known_ids()
    if db.scalar(select(ids.c.user_id).where(func.lower(ids.c.user_id) == uid).limit(1)) is not None:
        _deny(db, user.name, uid, action, "user_exists")
    try:
        email = _clean_email(body.email)
    except ValueError:
        _deny(db, user.name, "-", action, "invalid_account")
    if email and db.scalar(select(UserAccount.user_id).where(UserAccount.email == email).limit(1)):
        _deny(db, user.name, "-", action, "email_in_use")

    if body.role is not None:
        if body.role not in ROLE_PERMISSIONS or db.get(Engagement, (body.client_id, body.engagement_id)) is None:
            _deny(db, user.name, uid, action, "invalid_account")

    db.add(UserAccount(
        user_id=uid,
        display_name=(body.display_name or "").strip() or None,
        email=email,
    ))
    if hashed:
        db.add(UserCredential(user_id=uid, password_hash=hashed, must_change_password=True))
    role_grant = None
    if body.role is not None:
        role_grant = UserEngagementRole(
            user_id=uid,
            client_id=body.client_id,
            engagement_id=body.engagement_id,
            role=body.role,
            granted_by=user.name,
        )
        db.add(role_grant)

    try:
        db.flush()
        cid = add_system_audit(
            db, actor=user.name, target=uid, action=action,
            login_type="password" if hashed else "external_or_unprovisioned"
        )
        role_cid = None
        if role_grant is not None:
            role_cid = add_audit(
                db,
                client_id=role_grant.client_id,
                entity_type="user_engagement_role",
                entity_id=str(role_grant.id),
                action="role_granted",
                actor=user.name,
                data={
                    "user_id": uid,
                    "engagement_id": role_grant.engagement_id,
                    "role": role_grant.role,
                    "active": True,
                },
            )
        notify_active_admins(
            db,
            notification_type="user_created",
            title="Đã tạo tài khoản",
            message=f"Đã tạo tài khoản nhân viên {uid}.",
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        _deny(db, user.name, uid, action, "conflict")

    response.headers["X-Correlation-ID"] = cid
    log_audit(
        action=action, outcome="success", entity_type="user_account",
        entity_id="-", correlation_id=cid
    )
    if role_grant is not None:
        log_audit(
            action="role_granted",
            outcome="success",
            entity_type="user_engagement_role",
            entity_id=str(role_grant.id),
            correlation_id=role_cid,
        )
    return _output(db, uid)

def _profile(db, uid):
    account = db.get(UserAccount, uid, with_for_update=True)
    if account is None:
        # Legacy users may have no profile. Initialize atomically under concurrent updates.
        if db.get_bind().dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        db.execute(insert(UserAccount).values(user_id=uid).on_conflict_do_nothing(
            index_elements=[UserAccount.user_id]))
        account = db.get(UserAccount, uid, with_for_update=True)
    return account


@router.patch("/users/{user_id}", response_model=AdminUserOut)
def update_user(user_id: str, body: UserUpdate, response: Response, db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    action = "user_updated"
    _require(db, user, action)
    if not _known(db, user_id):
        _deny(db, user.name, "-", action, "not_found")
    if not body.model_fields_set:
        _deny(db, user.name, user_id, action, "invalid_account")
    account = _profile(db, user_id)
    if account.deleted_at is not None:
        _deny(db, user.name, user_id, action, "not_found")
    changed_fields = []
    if "display_name" in body.model_fields_set:
        account.display_name = (body.display_name or "").strip() or None
        changed_fields.append("display_name")
    if "email" in body.model_fields_set:
        try:
            email = _clean_email(body.email)
        except ValueError:
            _deny(db, user.name, user_id, action, "invalid_account")
        if email and db.scalar(
            select(UserAccount.user_id).where(
                UserAccount.email == email,
                UserAccount.user_id != user_id,
            ).limit(1)
        ):
            _deny(db, user.name, user_id, action, "email_in_use")
        account.email = email
        changed_fields.append("email")
    notify_active_admins(
        db,
        notification_type="user_updated",
        title="Đã cập nhật tài khoản",
        message=f"Đã cập nhật thông tin tài khoản {user_id}.",
    )
    try:
        cid = commit_system_audit(db, actor=user.name, target=user_id, action=action,
                                  changed_fields=changed_fields)
    except IntegrityError:
        db.rollback()
        _deny(db, user.name, user_id, action, "conflict")
    response.headers["X-Correlation-ID"] = cid
    return _output(db, user_id)


@router.patch("/users/{user_id}/status", response_model=AdminUserOut)
def change_status(user_id: str, body: UserStatus, response: Response, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    action = "user_unlocked" if body.is_active else "user_locked"
    _require(db, user, action)
    if not _known(db, user_id):
        _deny(db, user.name, "-", action, "not_found")
    if user_id == user.name:
        _deny(db, user.name, user_id, action, "forbidden")
    # Admin-to-admin account disable requires operator revocation first: prevents administrative lockout.
    if not body.is_active and db.scalar(select(UserSystemRole.id).where(
        UserSystemRole.user_id == user_id, UserSystemRole.revoked_at.is_(None))) is not None:
        _deny(db, user.name, user_id, action, "system_role_operator_only")
    account = _profile(db, user_id)
    if account.deleted_at is not None:
        _deny(db, user.name, user_id, action, "not_found")
    credential = db.get(UserCredential, user_id, with_for_update=True)
    was_active = account.is_active and (credential is None or credential.is_active)
    # Explicit unlock also clears the local failed-password throttle, if present.
    account.is_active = body.is_active
    account.token_version += 1
    account.oidc_invalid_before = int(datetime.now(timezone.utc).timestamp())
    if credential:
        credential.is_active = body.is_active
        if body.is_active:
            credential.failed_attempts = 0
            credential.locked_until = None
    notify_active_admins(
        db,
        notification_type=action,
        title="Đã cập nhật trạng thái tài khoản",
        message=f"Tài khoản {user_id} đã được {'mở khóa' if body.is_active else 'khóa'}.",
    )
    cid = commit_system_audit(db, actor=user.name, target=user_id, action=action,
                              previous_active=was_active, is_active=body.is_active)
    response.headers["X-Correlation-ID"] = cid
    return _output(db, user_id)


@router.delete("/users/{user_id}", status_code=204)
def delete_user_account(user_id: str, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    action = "user_trashed"
    _require(db, user, action)
    if not _known(db, user_id):
        _deny(db, user.name, "-", action, "not_found")
    if user_id == user.name:
        _deny(db, user.name, user_id, action, "forbidden")
    if db.scalar(select(UserSystemRole.id).where(
        UserSystemRole.user_id == user_id, UserSystemRole.revoked_at.is_(None)
    )) is not None:
        _deny(db, user.name, user_id, action, "system_role_operator_only")

    account = _profile(db, user_id)
    if account.deleted_at is not None:
        _deny(db, user.name, user_id, action, "not_found")
    now = datetime.now(timezone.utc)
    account.deleted_was_active = account.is_active
    account.deleted_at = now
    account.deleted_by = user.name
    account.is_active = False
    account.token_version += 1
    account.oidc_invalid_before = int(now.timestamp())
    notify_active_admins(
        db,
        notification_type="user_account_trashed",
        title="Tài khoản đã được chuyển vào thùng rác",
        message=f"Tài khoản {user_id} đã được chuyển vào thùng rác và có thể khôi phục.",
    )
    cid = commit_system_audit(
        db, actor=user.name, target=user_id, action=action,
        previous_active=account.deleted_was_active,
    )
    return Response(status_code=204, headers={"X-Correlation-ID": cid})


@router.get("/system-audit")
def list_system_audit(db: Session = Depends(get_db), user: User = Depends(current_user),
                      limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0),
                      include_total: bool = False):
    require_system(user, USER_MANAGE)
    total = db.scalar(select(func.count()).select_from(SystemAuditLog)) or 0
    rows = db.scalars(select(SystemAuditLog).order_by(SystemAuditLog.created_at.desc(), SystemAuditLog.id)
                      .limit(limit).offset(offset)).all()
    items = [dict(id=r.id, actor=r.actor, target_user_id=r.target_user_id, action=r.action,
                  outcome=r.outcome, correlation_id=r.correlation_id, details=r.details,
                  created_at=r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc))
             for r in rows]
    if include_total:
        return {"total": total, "items": items}
    return items

