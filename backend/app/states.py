"""State machine theo hop dong trang thai o Annex B cua RFP.

"exported" la su kien tren phien ban da duyet, khong phai trang thai (RFP Annex B).
"""
from enum import StrEnum

from sqlalchemy.orm import Session

from .models import Document, StateEvent


class State(StrEnum):
    RECEIVED = "received"
    QUARANTINED = "quarantined"
    PROCESSING = "processing"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


ALLOWED: dict[State, set[State]] = {
    State.RECEIVED: {State.PROCESSING, State.QUARANTINED, State.REJECTED},
    State.PROCESSING: {State.NEEDS_REVIEW, State.FAILED, State.REJECTED, State.QUARANTINED},
    State.NEEDS_REVIEW: {State.APPROVED, State.REJECTED, State.PROCESSING},
    State.FAILED: {State.PROCESSING, State.REJECTED},
    State.APPROVED: {State.SUPERSEDED},
    State.QUARANTINED: {State.PROCESSING, State.REJECTED},
    State.REJECTED: set(),
    State.SUPERSEDED: set(),
}


class IllegalTransition(ValueError):
    pass


def check_transition(current: State, target: State) -> None:
    if target not in ALLOWED[current]:
        raise IllegalTransition(f"{current} -> {target}")


def transition_document(
    db: Session,
    document: Document,
    target: State,
    actor: str,
    reason: str,
) -> StateEvent | None:
    """Chuyển trạng thái tài liệu qua check_transition và ghi lịch sử vào state_events (G4T-5)."""
    current = State(document.status)
    if current == target:
        return None
    check_transition(current, target)
    document.status = target.value
    event = StateEvent(
        document_id=document.id,
        from_state=current.value,
        to_state=target.value,
        actor=actor,
        reason=reason,
    )
    db.add(event)
    db.flush()
    return event
    