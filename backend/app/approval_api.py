"""API duyệt / trả hồ sơ của Engagement Manager (G4T-33, ST18 Approve/Reject Document).

- Chỉ người có `document.approve` trong đúng engagement của lô mới xem danh sách chờ duyệt, duyệt hoặc trả.
  Không có role trong engagement -> 404; có role nhưng thiếu quyền -> 403 (ghi audit `denied`).
- Chỉ hồ sơ `WAITING_MANAGER_APPROVAL` (đã review) và không còn kiểm tra chặn mới được duyệt. Duyệt cả lô hay một
  tập hồ sơ đều ghi rõ hồ sơ được duyệt và hồ sơ bị loại kèm lý do (`batch_approvals`).
- Không tự duyệt: người gửi hồ sơ hoặc người review hồ sơ không duyệt được chính hồ sơ đó.
- Trả hồ sơ bắt buộc có lý do: về Reviewer (`RETURNED`, queue NEEDS_CORRECTION) hoặc về Requester
  (`NEEDS_RESUBMISSION`).
- Mỗi hồ sơ được duyệt / trả có một `approval_records`; audit cho lô và cho từng lần đổi trạng thái hồ sơ.
"""
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import review
from .audit import add_audit, log_audit, reject_with_audit
from .auth import User, current_user
from .authz import DOCUMENT_APPROVE, DOCUMENT_READ, batch_for
from .db import get_db
from .domain_models import ApprovalRecord, BatchApproval, ReviewCase, ReviewChange
from .errors import ApiError
from .models import Batch, Document, Submission
from .review_api import StatusCountsOut, _batch_scope, _iso, _scoped_counts

router = APIRouter(tags=["approval"])

# Hồ sơ ngoại lệ: không nằm trong phạm vi duyệt / export, hiển thị cho Manager kèm lý do
EXCEPTION_STATUSES = (review.NEEDS_RESUBMISSION, review.MANUAL_INVESTIGATION, review.PROCESSING_RETRY)


class ApproveIn(BaseModel):
    document_ids: list[str] | None = Field(default=None, max_length=500,
                                           description="null = mọi hồ sơ đủ điều kiện trong lô")
    note: str | None = Field(default=None, max_length=2000)


class ReturnIn(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=500)
    to: Literal["reviewer", "requester"]
    reason: str = Field(min_length=1, max_length=2000)


class PendingDocumentOut(BaseModel):
    document_id: str
    file_name: str
    review_queue: str | None
    review_status: str | None
    blocking: list[str]
    warnings: list[str]
    document_verdict: str | None
    reviewed_by: list[str]
    corrections: int
    eligible: bool
    ineligible_reason: str | None


class ExceptionDocumentOut(BaseModel):
    document_id: str
    file_name: str
    review_queue: str | None
    review_status: str | None
    triage_decision: str | None
    reason: str


class ApprovalSummaryOut(BaseModel):
    batch_id: str
    client_id: str
    engagement_id: str
    counts: StatusCountsOut
    pending: list[PendingDocumentOut]
    exceptions: list[ExceptionDocumentOut]


class ExcludedOut(BaseModel):
    document_id: str
    reason: str


class BatchDecisionOut(BaseModel):
    id: str
    batch_id: str
    engagement_id: str
    decision: str
    document_ids: list[str]
    excluded: list[ExcludedOut]
    returned_to: str | None
    actor: str
    correlation_id: str
    created_at: str | None


def _approver_batch(db: Session, user: User, batch_id: str, action: str) -> tuple[Batch, set[str]]:
    batch, perms = batch_for(db, user, batch_id)
    if DOCUMENT_APPROVE not in perms:
        reject_with_audit(db, ApiError("forbidden"), client_id=batch.client_id, entity_type="batch",
                          entity_id=batch.id, action=action, actor=user.name)
    return batch, perms


def _batch_documents(db: Session, batch: Batch) -> dict[str, Document]:
    docs = db.scalars(select(Document).join(Submission, Submission.document_id == Document.id)
                      .where(Submission.batch_id == batch.id).distinct()).all()
    return {d.id: d for d in docs}


def _people(db: Session, document_id: str) -> tuple[set[str], set[str]]:
    """(người gửi hồ sơ, người review hồ sơ) để chặn tự duyệt."""
    submitters = set(db.scalars(select(Submission.actor).where(Submission.document_id == document_id)))
    reviewers = set(db.scalars(select(ReviewChange.actor).join(ReviewCase, ReviewCase.id == ReviewChange.review_case_id)
                               .where(ReviewCase.document_id == document_id,
                                      ReviewChange.extracted_field_id.is_not(None))))
    reviewers |= set(db.scalars(select(ReviewCase.assigned_to).where(ReviewCase.document_id == document_id,
                                                                    ReviewCase.assigned_to.is_not(None))))
    return submitters, reviewers


def _ineligible_reason(db: Session, doc: Document, user: User) -> str | None:
    if doc.review_status != review.WAITING_MANAGER_APPROVAL:
        return "not_reviewed" if doc.review_status != review.APPROVED else "already_approved"
    run = review.latest_run(db, doc.id)
    if run is None:
        return "validation_blocking"
    summary = review.summarize_validation(db, doc, run)
    if summary.blocking:
        return "validation_blocking"
    if summary.warnings:
        return "validation_warning"
    submitters, reviewers = _people(db, doc.id)
    if user.name in submitters:
        return "self_submitted"
    if user.name in reviewers:
        return "self_reviewed"
    return None


def _exception_reason(doc: Document) -> str | None:
    if doc.triage_decision in review.NO_QUEUE_TRIAGE:
        return f"triage_{doc.triage_decision.lower()}"
    if doc.review_status in EXCEPTION_STATUSES:
        return doc.review_status.lower()
    if doc.review_queue == review.PROCESSING_ERROR:
        return "processing_error"
    return None


def _decision_out(row: BatchApproval) -> BatchDecisionOut:
    return BatchDecisionOut(id=row.id, batch_id=row.batch_id, engagement_id=row.engagement_id, decision=row.decision,
                            document_ids=row.document_ids, excluded=[ExcludedOut(**e) for e in row.excluded],
                            returned_to=row.returned_to, actor=row.actor, correlation_id=row.correlation_id,
                            created_at=_iso(row.created_at))


@router.get("/batches/{batch_id}/approval-summary", response_model=ApprovalSummaryOut)
def approval_summary(batch_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Tổng hợp lô cho Manager: số hồ sơ theo trạng thái, danh sách chờ duyệt và các hồ sơ ngoại lệ."""
    batch, perms = _approver_batch(db, user, batch_id, "approval_summary_viewed")
    counts = _scoped_counts(db, _batch_scope(user, batch, perms))
    pending, exceptions = [], []
    for doc in sorted(_batch_documents(db, batch).values(), key=lambda d: (d.received_at, d.id)):
        if doc.review_status == review.WAITING_MANAGER_APPROVAL:
            run = review.latest_run(db, doc.id)
            summary = review.summarize_validation(db, doc, run) if run else None
            _, reviewers = _people(db, doc.id)
            corrections = db.scalar(select(func.count()).select_from(ReviewChange).join(
                ReviewCase, ReviewCase.id == ReviewChange.review_case_id).where(
                ReviewCase.document_id == doc.id, ReviewChange.extracted_field_id.is_not(None))) or 0
            reason = _ineligible_reason(db, doc, user)
            pending.append(PendingDocumentOut(
                document_id=doc.id, file_name=doc.original_name, review_queue=doc.review_queue,
                review_status=doc.review_status, blocking=summary.blocking if summary else [],
                warnings=summary.warnings if summary else [],
                document_verdict=summary.document_verdict if summary else None, reviewed_by=sorted(reviewers),
                corrections=corrections,
                eligible=reason is None, ineligible_reason=reason))
            continue
        reason = _exception_reason(doc)
        if reason is not None:
            exceptions.append(ExceptionDocumentOut(document_id=doc.id, file_name=doc.original_name,
                                                   review_queue=doc.review_queue, review_status=doc.review_status,
                                                   triage_decision=doc.triage_decision, reason=reason))
    return ApprovalSummaryOut(batch_id=batch.id, client_id=batch.client_id, engagement_id=batch.engagement_id,
                              counts=counts, pending=pending, exceptions=exceptions)


@router.post("/batches/{batch_id}/approve", response_model=BatchDecisionOut)
def approve_batch(batch_id: str, body: ApproveIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Duyệt cả lô (document_ids = null) hoặc một tập hồ sơ. Hồ sơ không đủ điều kiện bị loại, có lý do."""
    batch, _ = _approver_batch(db, user, batch_id, "batch_approved")
    docs = _batch_documents(db, batch)
    if body.document_ids is None:
        candidates = [d for d in docs.values() if d.review_status == review.WAITING_MANAGER_APPROVAL]
        excluded = [{"document_id": d.id, "reason": _exception_reason(d) or "not_reviewed"}
                    for d in docs.values()
                    if d.review_status not in (review.WAITING_MANAGER_APPROVAL, review.APPROVED)]
    else:
        candidates, excluded = [], []
        for doc_id in dict.fromkeys(body.document_ids):  # bỏ trùng, giữ thứ tự
            if doc_id in docs:
                candidates.append(docs[doc_id])
            else:
                excluded.append({"document_id": doc_id, "reason": "not_in_batch"})
    approved = []
    for doc in candidates:
        reason = _ineligible_reason(db, doc, user)
        if reason is None:
            approved.append(doc)
        else:
            excluded.append({"document_id": doc.id, "reason": reason})
    if not approved:
        reject_with_audit(db, ApiError("nothing_to_approve"), client_id=batch.client_id, entity_type="batch",
                          entity_id=batch.id, action="batch_approved", actor=user.name,
                          data={"engagement_id": batch.engagement_id, "excluded": excluded})

    cid = add_audit(db, client_id=batch.client_id, entity_type="batch", entity_id=batch.id, action="batch_approved",
                    actor=user.name, data={"engagement_id": batch.engagement_id,
                                           "document_ids": [d.id for d in approved], "excluded": excluded})
    for doc in approved:
        db.add(ApprovalRecord(client_id=doc.client_id, document_id=doc.id, decision="approved", actor=user.name,
                              reason=(body.note or "").strip() or None))
        review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=None,
                                status=review.APPROVED, reason="manager_approved", correlation_id=cid,
                                data={"batch_id": batch.id})
    row = BatchApproval(client_id=batch.client_id, batch_id=batch.id, engagement_id=batch.engagement_id,
                        decision="approved", document_ids=[d.id for d in approved], excluded=excluded,
                        note=(body.note or "").strip() or None, actor=user.name, correlation_id=cid)
    db.add(row)
    db.commit()
    log_audit(action="batch_approved", outcome="success", entity_type="batch", entity_id=batch.id,
              correlation_id=cid)
    return _decision_out(row)


@router.post("/batches/{batch_id}/return", response_model=BatchDecisionOut)
def return_documents(batch_id: str, body: ReturnIn, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    """Trả hồ sơ đang chờ duyệt về Reviewer (sửa lại) hoặc Requester (gửi lại file). Bắt buộc có lý do."""
    batch, _ = _approver_batch(db, user, batch_id, "batch_returned")
    docs = _batch_documents(db, batch)
    ids = list(dict.fromkeys(body.document_ids))
    for doc_id in ids:
        if doc_id not in docs:
            raise ApiError("not_found", document_id=doc_id)
        if docs[doc_id].review_status != review.WAITING_MANAGER_APPROVAL:
            reject_with_audit(db, ApiError("review_not_allowed", document_id=doc_id), client_id=batch.client_id,
                              entity_type="batch", entity_id=batch.id, action="batch_returned", actor=user.name,
                              data={"document_id": doc_id})
    reason = body.reason.strip()
    if body.to == "reviewer":
        queue, status = review.NEEDS_CORRECTION, review.RETURNED
    else:
        queue, status = None, review.NEEDS_RESUBMISSION
    cid = add_audit(db, client_id=batch.client_id, entity_type="batch", entity_id=batch.id, action="batch_returned",
                    actor=user.name, data={"engagement_id": batch.engagement_id, "document_ids": ids,
                                           "to": body.to})
    for doc_id in ids:
        doc = docs[doc_id]
        db.add(ApprovalRecord(client_id=doc.client_id, document_id=doc.id, decision="returned", actor=user.name,
                              reason=reason))
        # Expose Manager's return reason in the document review history so Requester / Reviewer
        # can see why the document was sent back without granting access to the batch approval log.
        case = ReviewCase(client_id=doc.client_id, document_id=doc.id,
                          status="manager_returned", assigned_to=None)
        db.add(case)
        db.flush()
        db.add(ReviewChange(review_case_id=case.id, extracted_field_id=None, field_name="__manager_note__",
                            old_value=None, new_value=None, reason=reason, actor=user.name))
        review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=queue,
                                status=status, reason=f"manager_returned_to_{body.to}", correlation_id=cid,
                                data={"batch_id": batch.id})
    row = BatchApproval(client_id=batch.client_id, batch_id=batch.id, engagement_id=batch.engagement_id,
                        decision="returned", document_ids=ids, excluded=[], returned_to=body.to, note=reason,
                        actor=user.name, correlation_id=cid)
    db.add(row)
    db.commit()
    log_audit(action="batch_returned", outcome="success", entity_type="batch", entity_id=batch.id,
              correlation_id=cid)
    return _decision_out(row)


@router.get("/batches/{batch_id}/approvals", response_model=list[BatchDecisionOut])
def list_batch_decisions(batch_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Lịch sử duyệt / trả của lô (Manager, Reviewer). Requester không xem danh sách hồ sơ của người khác."""
    batch, perms = batch_for(db, user, batch_id)
    if DOCUMENT_APPROVE not in perms and DOCUMENT_READ not in perms:
        raise ApiError("forbidden")
    rows = db.scalars(select(BatchApproval).where(BatchApproval.batch_id == batch.id)
                      .order_by(BatchApproval.created_at, BatchApproval.id)).all()
    return [_decision_out(r) for r in rows]
