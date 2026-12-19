"""Ghi audit và log vận hành cho thao tác quản trị (G4T-95).

- `add_audit`: thêm một dòng `audit_logs` vào session hiện tại; người gọi tự commit.
- `log_audit`: một dòng log `audit_event ...` chỉ chứa mã định danh và outcome, không chứa tên khách hàng,
  mã số thuế, token hay nội dung hồ sơ.
- `reject_with_audit`: ghi audit cho lần bị từ chối hoặc xung đột (403, 409) rồi ném lại lỗi, kèm
  `X-Correlation-ID` trong response.
"""
import logging
from typing import NoReturn
from uuid import uuid4

from sqlalchemy.orm import Session

from .domain_models import AuditLog
from .errors import ApiError

logger = logging.getLogger("thtax.audit")
if not logger.handlers:
    # uvicorn chỉ cấu hình logger của nó; không có handler này thì dòng audit_event không bao giờ ra `docker compose logs api`.
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)

OUTCOME_SUCCESS = "success"
OUTCOME_DENIED = "denied"
OUTCOME_CONFLICT = "conflict"

# Mã lỗi API -> outcome ghi trong audit.
_ERROR_OUTCOMES = {
    "forbidden": OUTCOME_DENIED,
    "role_already_granted": OUTCOME_CONFLICT,
    "engagement_exists": OUTCOME_CONFLICT,
    "job_not_retryable": OUTCOME_CONFLICT,
    "review_not_allowed": OUTCOME_CONFLICT,
    "review_blocked": OUTCOME_CONFLICT,
    "nothing_to_approve": OUTCOME_CONFLICT,
    "export_not_allowed": OUTCOME_CONFLICT,
    "nothing_to_export": OUTCOME_CONFLICT,
}


def add_audit(
    db: Session,
    *,
    client_id: str,
    entity_type: str,
    entity_id: str,
    action: str,
    actor: str,
    outcome: str = OUTCOME_SUCCESS,
    correlation_id: str | None = None,
    data: dict | None = None,
) -> str:
    """Thêm sự kiện audit vào session và trả về correlation ID (tạo mới nếu chưa có)."""
    correlation_id = correlation_id or str(uuid4())
    db.add(AuditLog(
        client_id=client_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        actor=actor,
        correlation_id=correlation_id,
        after_data={**(data or {}), "outcome": outcome},
    ))
    return correlation_id


def log_audit(
    *, action: str, outcome: str, entity_type: str, entity_id: str, correlation_id: str,
) -> None:
    """Dòng log đối chiếu với audit_logs qua correlation_id. Gọi sau khi commit thành công."""
    logger.info(
        "audit_event action=%s outcome=%s entity_type=%s entity_id=%s correlation_id=%s",
        action, outcome, entity_type, entity_id, correlation_id,
    )


def reject_unrecorded(exc: ApiError, *, action: str, entity_type: str) -> NoReturn:
    """Lần bị từ chối chưa có client hợp lệ để gắn audit: chỉ ghi log vận hành và trả correlation ID.

    Dùng cùng một dạng phản hồi (có `X-Correlation-ID`) cho cả client tồn tại và không tồn tại để người
    không có quyền không dò được khách hàng nào có thật.
    """
    outcome = _ERROR_OUTCOMES.get(exc.code)
    if outcome is None:
        raise exc
    exc.correlation_id = str(uuid4())
    log_audit(action=action, outcome=outcome, entity_type=entity_type, entity_id="-",
              correlation_id=exc.correlation_id)
    raise exc


def reject_with_audit(
    db: Session,
    exc: ApiError,
    *,
    client_id: str,
    entity_type: str,
    entity_id: str,
    action: str,
    actor: str,
    data: dict | None = None,
) -> NoReturn:
    """Ghi audit cho lần thao tác bị từ chối hoặc trùng, rồi ném lại `exc`.

    Chỉ dùng khi đã biết `client_id` tồn tại (cột audit_logs.client_id bắt buộc). Các lỗi 404 và lỗi
    xác thực không đi qua đây vì không có đối tượng hợp lệ để gắn sự kiện.
    """
    outcome = _ERROR_OUTCOMES.get(exc.code)
    if outcome is None:
        raise exc
    db.rollback()  # bỏ các thay đổi dở dang của thao tác thất bại trước khi ghi sự kiện
    correlation_id = add_audit(
        db, client_id=client_id, entity_type=entity_type, entity_id=entity_id, action=action,
        actor=actor, outcome=outcome, data={**(data or {}), "error_code": exc.code},
    )
    db.commit()
    log_audit(action=action, outcome=outcome, entity_type=entity_type, entity_id=entity_id,
              correlation_id=correlation_id)
    exc.correlation_id = correlation_id
    raise exc
