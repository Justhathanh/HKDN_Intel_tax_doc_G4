"""Phân quyền theo khách hàng, engagement và role cho mọi API (G4T-94, G4T-65, RFP SEC 01).

Ma trận quyền theo PO (Mạnh Hùng, 06/12):
- requester: gửi, phân loại tiếp nhận (triage) và theo dõi hồ sơ/job do CHÍNH MÌNH gửi trong engagement được
  giao; export hồ sơ đã được Manager duyệt trong engagement đó (G4T-60); không duyệt.
- reviewer: xem hồ sơ trong engagement được giao, sửa field và gửi kết quả review (G4T-98).
- engagement_manager: quản lý hồ sơ, retry thủ công, duyệt / trả hồ sơ đã review (G4T-33) trong engagement được
  giao; không duyệt hồ sơ do chính mình gửi hoặc review; export hồ sơ đã duyệt (G4T-60); tạo engagement mới
  cho khách hàng được giao, sửa / đóng engagement mình quản lý (G4T-106).
- administrator (cấp hệ thống): quản lý khách hàng, engagement, phân quyền. Khi có sự cố được can thiệp vào việc của
  Reviewer và Engagement Manager ở mọi engagement (`ADMIN_ENGAGEMENT_PERMISSIONS`); mỗi thao tác có lý do và audit
  (`admin_intervention.py`), không được tự duyệt.

Nguyên tắc:
- Phạm vi lấy từ CHÍNH tài nguyên trong database, không từ giá trị người gọi gửi.
- Tài liệu dùng chung theo `client_id + sha256` (file trùng giữa hai engagement chỉ có một dòng `documents`),
  nên phạm vi engagement của tài liệu đi qua `submissions` → `batches.engagement_id`, người gửi là
  `submissions.actor`. Không kiểm engagement trên bảng `documents`.
- Không có quyền đọc → 404 `not_found`, giống hệt tài nguyên không tồn tại (chống dò ID).
  Đọc được nhưng thiếu quyền thao tác → 403 `forbidden`.
- API quản trị hệ thống: không phải administrator → 403 (không có dữ liệu khách hàng nào bị lộ qua 403).
"""
from typing import TypeVar

from sqlalchemy import and_, false, or_, select, true
from sqlalchemy.orm import Session

from .auth import User
from .errors import ApiError
from .models import Batch, Client, Document, Engagement, ProcessingJob, Submission

T = TypeVar("T")

# Quyền trong một engagement
BATCH_CREATE = "batch.create"
DOCUMENT_UPLOAD = "document.upload"
DOCUMENT_READ = "document.read"          # mọi hồ sơ trong engagement
DOCUMENT_READ_OWN = "document.read_own"  # chỉ hồ sơ do mình gửi
JOB_RETRY = "job.retry"
DOCUMENT_TRIAGE = "document.triage"      # G4T-98: quyết định tiếp nhận (ACCEPT, DUPLICATE, ...)
DOCUMENT_REVIEW = "document.review"      # G4T-98: sửa trường, lưu nháp, gửi kết quả review
DOCUMENT_APPROVE = "document.approve"    # G4T-33: Manager duyệt / trả hồ sơ đã review
EXPORT_CREATE = "export.create"          # G4T-60: tạo và tải export hồ sơ đã duyệt
ENGAGEMENT_LIFECYCLE = "engagement.lifecycle"  # G4T-106: tạo / sửa / đóng engagement trong khách hàng được giao

# Quyền cấp hệ thống
CLIENT_CREATE = "client.create"
CLIENT_LIST_ALL = "client.list_all"
ENTITY_MANAGE = "entity.manage"
ENGAGEMENT_MANAGE = "engagement.manage"
ROLE_GRANT = "role.grant"
USER_MANAGE = "user.manage"

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "requester": frozenset({BATCH_CREATE, DOCUMENT_UPLOAD, DOCUMENT_READ_OWN, DOCUMENT_TRIAGE, EXPORT_CREATE}),
    "reviewer": frozenset({DOCUMENT_READ, DOCUMENT_REVIEW}),
    "engagement_manager": frozenset({DOCUMENT_READ, JOB_RETRY, DOCUMENT_APPROVE, EXPORT_CREATE, ENGAGEMENT_LIFECYCLE}),
}
SYSTEM_PERMISSIONS: dict[str, frozenset[str]] = {
    "administrator": frozenset({CLIENT_CREATE, CLIENT_LIST_ALL, ENTITY_MANAGE, ENGAGEMENT_MANAGE, ROLE_GRANT, USER_MANAGE}),
}
ENGAGEMENT_ROLES = tuple(ROLE_PERMISSIONS)
# Phạm vi Administrator được can thiệp. Mở rộng hay thu hẹp thì chỉ sửa dòng này.
ADMIN_ENGAGEMENT_PERMISSIONS = frozenset({DOCUMENT_READ, DOCUMENT_REVIEW, DOCUMENT_APPROVE, JOB_RETRY})


def engagement_scopes(db: Session, user: User) -> set[tuple[str, str]]:
    if user.is_admin:
        return set(db.execute(select(Engagement.client_id, Engagement.code)).all())
    return set(user.engagement_roles)


def engagement_permissions(user: User, client_id: str, engagement_id: str) -> set[str]:
    perms: set[str] = set(ADMIN_ENGAGEMENT_PERMISSIONS) if user.is_admin else set()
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
    return {client_id for client_id, _ in user.engagement_roles}


def require_engagement(user: User, client_id: str, engagement_id: str, permission: str) -> set[str]:
    """Quyền trong đúng engagement: không có role nào → 404, có role nhưng thiếu quyền → 403."""
    perms = engagement_permissions(user, client_id, engagement_id)
    if not perms:
        raise ApiError("not_found")
    if permission not in perms:
        raise ApiError("forbidden")
    return perms


def client_for(db: Session, user: User, client_id: str, permission: str) -> Client:
    """Thao tác cấp khách hàng (vd. thêm pháp nhân) chỉ dành cho quyền hệ thống."""
    client = db.get(Client, client_id)
    if client is None:
        raise ApiError("not_found")
    if permission in system_permissions(user):
        return client
    if client_id in client_ids_with_access(user):
        raise ApiError("forbidden")
    raise ApiError("not_found")


def batch_for(db: Session, user: User, batch_id: str, permission: str | None = None) -> tuple[Batch, set[str]]:
    """Lô hồ sơ trong engagement người dùng được giao. `permission` = quyền thao tác cần có thêm."""
    batch = db.get(Batch, batch_id)
    if batch is None:
        raise ApiError("not_found")
    perms = engagement_permissions(user, batch.client_id, batch.engagement_id)
    if not perms:
        raise ApiError("not_found")
    if permission is not None and permission not in perms:
        raise ApiError("forbidden")
    return batch, perms


def can_read_all(perms: set[str]) -> bool:
    return DOCUMENT_READ in perms


def _visible_engagement_perms(db: Session, user: User, document_id: str) -> set[str] | None:
    """Gộp quyền ở các engagement mà người dùng THẤY được tài liệu này; None nếu không thấy ở đâu."""
    rows = db.execute(
        select(Batch.client_id, Batch.engagement_id, Submission.actor)
        .join(Batch, Batch.id == Submission.batch_id)
        .where(Submission.document_id == document_id)
    ).all()
    visible: set[str] | None = None
    for client_id, engagement_id, actor in rows:
        perms = engagement_permissions(user, client_id, engagement_id)
        if DOCUMENT_READ in perms or (DOCUMENT_READ_OWN in perms and actor == user.name):
            visible = (visible or set()) | perms
    return visible


def document_for(db: Session, user: User, document_id: str, permission: str | None = None) -> Document:
    document = db.get(Document, document_id)
    if document is None:
        raise ApiError("not_found")
    perms = _visible_engagement_perms(db, user, document.id)
    if perms is None:
        raise ApiError("not_found")
    if permission is not None and permission not in perms:
        raise ApiError("forbidden")
    return document


def job_for(db: Session, user: User, job_id: str, permission: str | None = None) -> ProcessingJob:
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise ApiError("not_found")
    document_for(db, user, job.document_id, permission)
    return job


def visible_documents_condition(user: User):
    """Điều kiện SQL trên `Submission` (đã join `Batch`) cho các hồ sơ người dùng được xem.

    Dùng để lọc danh sách TRƯỚC khi đếm `total` và phân trang.
    """
    if user.is_admin and DOCUMENT_READ in ADMIN_ENGAGEMENT_PERMISSIONS:
        return true()
    clauses = []
    for (client_id, engagement_id) in user.engagement_roles:
        perms = engagement_permissions(user, client_id, engagement_id)
        same_engagement = and_(Batch.client_id == client_id, Batch.engagement_id == engagement_id)
        if DOCUMENT_READ in perms:
            clauses.append(same_engagement)
        elif DOCUMENT_READ_OWN in perms:
            clauses.append(and_(same_engagement, Submission.actor == user.name))
    return or_(*clauses) if clauses else false()


def visible_document_ids(user: User):
    return (select(Submission.document_id)
            .join(Batch, Batch.id == Submission.batch_id)
            .where(Submission.document_id.is_not(None), visible_documents_condition(user)))
