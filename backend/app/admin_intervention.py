"""Administrator can thiệp vào việc của Reviewer / Engagement Manager khi có sự cố (G4T-112).

Quyền đọc và thao tác vẫn do `authz.py` quyết định. File này chỉ lo hai điều kiện đi kèm:
- Phải ghi lý do (thiếu -> 422 `reason_required`). Tắt bằng `REASON_REQUIRED = False`.
- Audit có thêm sự kiện `admin_intervention`, cùng correlation ID với sự kiện nghiệp vụ, để lọc riêng.
Administrator được cấp role có quyền đó trong đúng engagement thì làm việc như người giữ role, không tính là can thiệp.
Không tự duyệt: approval_api kiểm theo người gửi / người review nên áp dụng cho cả Administrator.
"""
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import add_audit
from .auth import User
from .authz import ROLE_PERMISSIONS
from .errors import ApiError
from .models import Batch, Document, Submission

REASON_REQUIRED = True
ACTION = "admin_intervention"


@dataclass(frozen=True)
class Intervention:
    permission: str
    reason: str | None

    def record(self, db: Session, target: Document | Batch, *, user: User, action: str, correlation_id: str) -> None:
        add_audit(db, client_id=target.client_id, entity_type="batch" if isinstance(target, Batch) else "document",
                  entity_id=target.id, action=ACTION, actor=user.name, correlation_id=correlation_id,
                  data={"action": action, "permission": self.permission, "reason": self.reason})


def _granted_by_role(db: Session, user: User, target: Document | Batch, permission: str) -> bool:
    """Tài liệu dùng chung giữa các engagement: có role phù hợp ở một engagement chứa tài liệu là đủ, như authz."""
    if isinstance(target, Batch):
        scopes = [(target.client_id, target.engagement_id)]
    else:
        scopes = db.execute(select(Batch.client_id, Batch.engagement_id).distinct()
                            .join(Submission, Submission.batch_id == Batch.id)
                            .where(Submission.document_id == target.id)).all()
    return any(permission in ROLE_PERMISSIONS.get(role, ())
               for scope in scopes for role in user.engagement_roles.get(tuple(scope), ()))


def begin(db: Session, user: User, target: Document | Batch, permission: str, reason: str | None) -> Intervention | None:
    """Gọi sau khi đã kiểm quyền. None = thao tác bình thường theo role."""
    if not user.is_admin or _granted_by_role(db, user, target, permission):
        return None
    reason = (reason or "").strip() or None
    if REASON_REQUIRED and reason is None:
        raise ApiError("reason_required")
    return Intervention(permission, reason)
