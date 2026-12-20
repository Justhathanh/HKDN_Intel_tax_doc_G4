
"""Phân quyền theo khách hàng, engagement và role cho mọi API (G4T-94, G4T-65, G4T-98, RFP SEC 01).

Ma trận quyền:
- requester: tạo batch, upload, đọc hồ sơ do chính mình gửi và triage hồ sơ của mình.
- reviewer: đọc hồ sơ trong engagement được giao, chỉnh sửa field và gửi kết quả review.
- engagement_manager: tạo batch, upload, đọc hồ sơ trong engagement và retry job.
- administrator: quản lý khách hàng, engagement, pháp nhân và phân quyền cấp hệ thống.
  Không mặc nhiên được đọc nội dung chứng từ.

Nguyên tắc:
- Phạm vi quyền lấy từ tài nguyên trong database, không lấy từ dữ liệu người gọi gửi.
- Tài liệu dùng chung theo client_id + sha256; phạm vi engagement được xác định qua
  submissions -> batches.engagement_id, người gửi qua submissions.actor.
- Không có quyền đọc -> 404 not_found.
- Có quyền đọc nhưng thiếu quyền thao tác -> 403 forbidden.
- API quản trị hệ thống chỉ dành cho administrator.
"""

from typing import TypeVar

from sqlalchemy import and_, false, or_, select
from sqlalchemy.orm import Session

from .auth import User
from .errors import ApiError
from .models import Batch, Client, Document, ProcessingJob, Submission

T = TypeVar("T")

# Quyền trong engagement
BATCH_CREATE = "batch.create"
DOCUMENT_UPLOAD = "document.upload"
DOCUMENT_READ = "document.read"
DOCUMENT_READ_OWN = "document.read_own"
DOCUMENT_TRIAGE = "document.triage"
DOCUMENT_REVIEW = "document.review"
DOCUMENT_APPROVE = "document.approve"
EXPORT_CREATE = "export.create"
JOB_RETRY = "job.retry"

# Quyền cấp hệ thống
CLIENT_CREATE = "client.create"
CLIENT_LIST_ALL = "client.list_all"
ENTITY_MANAGE = "entity.manage"
ENGAGEMENT_MANAGE = "engagement.manage"
ROLE_GRANT = "role.grant"

# Ma trận quyền theo engagement
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
   "requester": frozenset({
    BATCH_CREATE,
    DOCUMENT_UPLOAD,
    DOCUMENT_READ_OWN,
    DOCUMENT_TRIAGE,
    EXPORT_CREATE,
}),
    "reviewer": frozenset({
        DOCUMENT_READ,
        DOCUMENT_REVIEW,
    }),
  "engagement_manager": frozenset({
      BATCH_CREATE,
      DOCUMENT_UPLOAD,
      DOCUMENT_READ,
      DOCUMENT_TRIAGE,
      DOCUMENT_APPROVE,
      EXPORT_CREATE,
      JOB_RETRY,
  }),
}

# Ma trận quyền cấp hệ thống
SYSTEM_PERMISSIONS: dict[str, frozenset[str]] = {
    "administrator": frozenset({
        CLIENT_CREATE,
        CLIENT_LIST_ALL,
        ENTITY_MANAGE,
        ENGAGEMENT_MANAGE,
        ROLE_GRANT,
    }),
}

ENGAGEMENT_ROLES = tuple(ROLE_PERMISSIONS)


def engagement_permissions(
    user: User,
    client_id: str,
    engagement_id: str,
) -> set[str]:
    perms: set[str] = set()

    for role in user.engagement_roles.get((client_id, engagement_id), ()):
        perms |= ROLE_PERMISSIONS.get(role, frozenset())

    return perms


def system_permissions(user: User) -> set[str]:
    perms: set[str] = set()

    for role in user.system_roles:
        perms |= SYSTEM_PERMISSIONS.get(role, frozenset())

    return perms


def require_system(user: User, permission: str) -> None:
    if permission not in system_permissions(user):
        raise ApiError("forbidden")


def client_ids_with_access(user: User) -> set[str]:
    return {
        client_id
        for client_id, _ in user.engagement_roles
    }


def require_engagement(
    user: User,
    client_id: str,
    engagement_id: str,
    permission: str,
) -> set[str]:
    """Kiểm tra quyền trong đúng engagement."""

    perms = engagement_permissions(user, client_id, engagement_id)

    if not perms:
        raise ApiError("not_found")

    if permission not in perms:
        raise ApiError("forbidden")

    return perms


def client_for(
    db: Session,
    user: User,
    client_id: str,
    permission: str,
) -> Client:
    """Thao tác cấp khách hàng chỉ dành cho quyền hệ thống."""

    client = db.get(Client, client_id)

    if client is None:
        raise ApiError("not_found")

    if permission in system_permissions(user):
        return client

    if client_id in client_ids_with_access(user):
        raise ApiError("forbidden")

    raise ApiError("not_found")


def batch_for(
    db: Session,
    user: User,
    batch_id: str,
    permission: str | None = None,
) -> tuple[Batch, set[str]]:
    """Lấy batch trong engagement người dùng được giao."""

    batch = db.get(Batch, batch_id)

    if batch is None:
        raise ApiError("not_found")

    perms = engagement_permissions(
        user,
        batch.client_id,
        batch.engagement_id,
    )

    if not perms:
        raise ApiError("not_found")

    if permission is not None and permission not in perms:
        raise ApiError("forbidden")

    return batch, perms


def can_read_all(perms: set[str]) -> bool:
    return DOCUMENT_READ in perms


def _visible_engagement_perms(
    db: Session,
    user: User,
    document_id: str,
) -> set[str] | None:
    """Gộp quyền tại các engagement mà người dùng được phép đọc tài liệu."""

    rows = db.execute(
        select(
            Batch.client_id,
            Batch.engagement_id,
            Submission.actor,
        )
        .join(Batch, Batch.id == Submission.batch_id)
        .where(Submission.document_id == document_id)
    ).all()

    visible: set[str] | None = None

    for client_id, engagement_id, actor in rows:
        perms = engagement_permissions(
            user,
            client_id,
            engagement_id,
        )

        can_read = (
            DOCUMENT_READ in perms
            or (
                DOCUMENT_READ_OWN in perms
                and actor == user.name
            )
        )

        if can_read:
            visible = (visible or set()) | perms

    return visible


def document_for(
    db: Session,
    user: User,
    document_id: str,
    permission: str | None = None,
    allow_blocked: bool = False,
) -> Document:
    """Kiểm tra quyền đọc và quyền thao tác trên tài liệu."""

    document = db.get(Document, document_id)

    if document is None:
        raise ApiError("not_found")

    perms = _visible_engagement_perms(
        db,
        user,
        document.id,
    )

    if perms is None:
        raise ApiError("not_found")

    # Rejected/quarantined records are not readable as documents, even by an otherwise
    # authorized engagement member. Generic submission history is handled separately.
    if document.status in ("rejected", "quarantined") and not allow_blocked:
        raise ApiError("not_found")

    if permission is not None and permission not in perms:
        raise ApiError("forbidden")

    return document


def job_for(
    db: Session,
    user: User,
    job_id: str,
    permission: str | None = None,
) -> ProcessingJob:
    """Kiểm tra quyền truy cập job thông qua tài liệu liên quan."""

    job = db.get(ProcessingJob, job_id)

    if job is None:
        raise ApiError("not_found")

    document_for(
        db,
        user,
        job.document_id,
        permission,
    )

    return job


def visible_documents_condition(user: User):
    """Điều kiện SQL lọc hồ sơ theo engagement và người gửi."""

    clauses = []

    for client_id, engagement_id in user.engagement_roles:
        perms = engagement_permissions(
            user,
            client_id,
            engagement_id,
        )

        same_engagement = and_(
            Batch.client_id == client_id,
            Batch.engagement_id == engagement_id,
        )

        if DOCUMENT_READ in perms:
            clauses.append(same_engagement)

        elif DOCUMENT_READ_OWN in perms:
            clauses.append(
                and_(
                    same_engagement,
                    Submission.actor == user.name,
                )
            )

    return or_(*clauses) if clauses else false()


def visible_document_ids(user: User):
    return (
        select(Submission.document_id)
        .join(Batch, Batch.id == Submission.batch_id)
        .join(Document, Document.id == Submission.document_id)
        .where(
            Submission.document_id.is_not(None),
            Document.status.notin_(("rejected", "quarantined")),
            visible_documents_condition(user),
        )
    )
