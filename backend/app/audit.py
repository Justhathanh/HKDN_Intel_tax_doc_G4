"""Ghi audit và log vận hành cho thao tác quản trị (G4T-95).

- `add_audit`: thêm một dòng `audit_logs` vào session hiện tại; người gọi tự commit.
- `log_audit`: một dòng log `audit_event ...` chỉ chứa mã định danh và outcome, không chứa tên khách hàng,
  mã số thuế, token hay nội dung hồ sơ.
- `reject_with_audit`: ghi audit cho lần bị từ chối hoặc xung đột (403, 409) rồi ném lại lỗi, kèm
  `X-Correlation-ID` trong response.
"""
import logging
from typing import NoReturn
from uuid import UUID, uuid4

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from .domain_models import ApprovalRecord, AuditLog, ReviewCase, ReviewChange
from .models import Document, StateEvent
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
    "engagement_closed": OUTCOME_CONFLICT,
    "resubmit_not_allowed": OUTCOME_CONFLICT,
    "invalid_field_value": OUTCOME_CONFLICT,
    "invalid_replacement": OUTCOME_CONFLICT,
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


# Sprint 4 – metadata-only helpers for document and worker events; preserve the PR #37 API.
def correlation(value=None):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return str(uuid4())


def record(db, *, client_id, actor, action, entity_type, entity_id, cid,
           outcome="success", **metadata):
    # Callers must supply only server-derived ids, enum codes and counters.
    # Unknown metadata keys are rejected rather than persisting arbitrary payloads.
    allowed = {"document_id", "job_id", "submission_id", "batch_id",
               "attempt_no", "from_state", "to_state", "error_code",
               "sha256", "size", "retry_of_job_id", "will_retry",
               "review_case_id", "approval_id", "replay", "signature_status"}
    if not metadata.keys() <= allowed:
        raise ValueError("Unsupported audit metadata")
    return add_audit(db, client_id=client_id, actor=actor, action=action,
                     entity_type=entity_type, entity_id=str(entity_id),
                     correlation_id=correlation(cid), outcome=outcome, data=metadata)


def denied(action, cid, code):
    # No attacker-controlled resource identifier, token, file name or tenant lookup.
    logger.warning("security_denied action=%s correlation_id=%s error_code=%s", action, cid, code)


@event.listens_for(Session, "after_flush")
def audit_workflow_records(db, flush_context):
    """Hook actual persisted workflow records; never copy review text or reason.
    Uses the same transaction, including if another module adds a review record.
    """
    connection = db.connection()
    for item in tuple(db.new):
        if isinstance(item, StateEvent):
            tenant = connection.scalar(select(Document.client_id).where(Document.id == item.document_id))
            if tenant:
                action, kind, resource = "document_state_changed", "document", item.document_id
                metadata = {"from_state": item.from_state, "to_state": item.to_state}
            else:
                continue
        elif isinstance(item, ReviewChange):
            case = connection.execute(select(ReviewCase.client_id, ReviewCase.document_id)
                                      .where(ReviewCase.id == item.review_case_id)).first()
            if not case:
                continue
            tenant, document_id = case
            action, kind, resource = "document_reviewed", "document", document_id
            metadata = {"review_case_id": item.review_case_id}
        elif isinstance(item, ApprovalRecord):
            tenant, resource = item.client_id, item.document_id
            if item.decision not in ("approved", "rejected", "approve", "reject"):
                continue
            action = "document_approved" if item.decision in ("approved", "approve") else "document_rejected"
            kind = "document"
            metadata = {"approval_id": item.id}
        else:
            continue
        connection.execute(AuditLog.__table__.insert().values(
            client_id=tenant, actor=item.actor, action=action,
            entity_type=kind, entity_id=resource,
            correlation_id=correlation(db.info.get("audit_correlation_id")),
            after_data={"outcome": "success", **metadata}))
