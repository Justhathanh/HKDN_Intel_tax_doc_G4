"""API duyệt / trả hồ sơ của Engagement Manager (G4T-33, ST18 Approve/Reject Document).

- Chỉ người có `document.approve` trong đúng engagement của lô mới xem danh sách chờ duyệt, duyệt hoặc trả.
  Không có role trong engagement -> 404; có role nhưng thiếu quyền -> 403 (ghi audit `denied`).
- Chỉ hồ sơ `WAITING_MANAGER_APPROVAL` (đã review) và không còn kiểm tra chặn mới được duyệt. Duyệt cả lô hay một
  tập hồ sơ đều ghi rõ hồ sơ được duyệt và hồ sơ bị loại kèm lý do (`batch_approvals`).
- G4T-112: duyệt đúng phiên bản dữ liệu Reviewer đã gửi (`review_integrity.data_version`); dữ liệu đổi sau khi gửi thì
  phải trả về Reviewer. Hóa đơn trùng định danh với chứng từ khác chỉ duyệt được khi Manager ghi lý do (có audit).
- Không tự duyệt: người gửi hồ sơ hoặc người review hồ sơ không duyệt được chính hồ sơ đó.
- Trả hồ sơ bắt buộc có lý do: về Reviewer (`RETURNED`, queue NEEDS_CORRECTION) hoặc về Requester
  (`NEEDS_RESUBMISSION`).
- Mỗi hồ sơ được duyệt / trả có một `approval_records`; audit cho lô và cho từng lần đổi trạng thái hồ sơ.
- G4T-105: EM Reject (`POST /batches/{id}/reject`, bắt buộc lý do) trả hồ sơ về Requester; Requester xem kết quả
  và lý do (`GET /documents/{id}/decision`) rồi gửi lại hoặc thay bằng file mới (`POST /documents/{id}/resubmit`).
  Hồ sơ gửi lại luôn quay về Reviewer trước, không đi thẳng tới EM. Chỉ hồ sơ APPROVED mới export được (G4T-60).
"""
from dataclasses import dataclass, field
from typing import Literal

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from . import admin_intervention, jobs, review, review_integrity
from .audit import add_audit, log_audit, reject_with_audit
from .auth import User, current_user
from .authz import (
    DOCUMENT_APPROVE,
    DOCUMENT_READ,
    DOCUMENT_TRIAGE,
    JOB_RETRY,
    batch_for,
    document_for,
    engagement_permissions,
    engagement_scopes,
)
from .db import get_db
from .domain_models import ApprovalRecord, BatchApproval, ReviewCase, ReviewChange
from .errors import ApiError
from .models import Batch, Document, Submission
from .review_api import IdentityCollisionOut, StatusCountsOut, _batch_scope, _iso, _scoped_counts, collisions_out
from .states import State

router = APIRouter(tags=["approval"])


def _now() -> datetime:
    return datetime.now(timezone.utc)

# Hồ sơ ngoại lệ: không nằm trong phạm vi duyệt / export, hiển thị cho Manager kèm lý do
EXCEPTION_STATUSES = (review.NEEDS_RESUBMISSION, review.MANUAL_INVESTIGATION, review.PROCESSING_RETRY,
                      review.SUPERSEDED)


class IdentityOverrideIn(BaseModel):
    document_id: str
    reason: str = Field(min_length=1, max_length=1000, description="Vì sao vẫn duyệt dù trùng định danh hóa đơn")


class ApproveIn(BaseModel):
    document_ids: list[str] | None = Field(default=None, max_length=500,
                                           description="null = mọi hồ sơ đủ điều kiện trong lô")
    note: str | None = Field(default=None, max_length=2000, description="Bắt buộc khi Administrator can thiệp")
    expected_versions: dict[str, str] = Field(
        default_factory=dict, description="document_id -> data_version Manager đang xem; khác hiện tại thì không duyệt")
    identity_overrides: list[IdentityOverrideIn] = Field(
        default_factory=list, max_length=500, description="Lý do duyệt từng hồ sơ bị trùng định danh hóa đơn")

    @model_validator(mode="after")
    def _override_reasons(self):
        ids = [item.document_id for item in self.identity_overrides]
        if len(ids) != len(set(ids)):
            raise ValueError("Mỗi hồ sơ chỉ có một lý do override.")
        if any(not item.reason.strip() for item in self.identity_overrides):
            raise ValueError("Cần ghi lý do override.")
        return self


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
    data_version: str | None = Field(description="Gửi lại ở expected_versions khi duyệt")
    submitted_version: str | None
    identity_collisions: list[IdentityCollisionOut]
    needs_override: bool = Field(description="Chỉ còn vướng trùng định danh: duyệt được khi có lý do override")


class ExceptionDocumentOut(BaseModel):
    document_id: str
    file_name: str
    review_queue: str | None
    review_status: str | None
    triage_decision: str | None
    reason: str
    job_id: str | None = Field(description="Job extract mới nhất")
    job_status: str | None
    attempt_no: int | None
    error_code: str | None
    can_retry: bool = Field(description="Gọi được POST /jobs/{job_id}/retry")
    can_reprocess: bool = Field(description="Gọi được POST /documents/{document_id}/reprocess")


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
    # Người bấm gửi Manager cũng là người review, kể cả khi hồ sơ do Reviewer khác nhận trước đó.
    reviewers |= set(db.scalars(select(ReviewChange.actor).join(ReviewCase, ReviewCase.id == ReviewChange.review_case_id)
                                .where(ReviewCase.document_id == document_id,
                                       ReviewChange.field_name == review_integrity.SUBMITTED_VERSION)))
    return submitters, reviewers


@dataclass(frozen=True)
class Eligibility:
    reason: str | None  # None = duyệt được
    version: str | None = None
    submitted: str | None = None
    collisions: list[review_integrity.Collision] = field(default_factory=list)


def _ineligible_reason(db: Session, doc: Document, user: User) -> str | None:
    """Các điều kiện không phụ thuộc phiên bản dữ liệu hay định danh hóa đơn."""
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


def _eligibility(db: Session, doc: Document, user: User, *, expected: str | None = None,
                 overridden: bool = False) -> Eligibility:
    """Kiểm tra đầy đủ trước khi duyệt.

    - `stale_version`: khác phiên bản Manager đang xem trên màn hình.
    - `version_mismatch`: dữ liệu đã đổi so với lúc Reviewer gửi. `version_missing`: hồ sơ gửi trước G4T-112, chưa có
      phiên bản để đối chiếu. Cả hai đều phải trả về Reviewer để gửi lại.
    - `identity_collision`: trùng định danh hóa đơn với chứng từ khác và chưa có lý do override.
    """
    reason = _ineligible_reason(db, doc, user)
    if doc.review_status != review.WAITING_MANAGER_APPROVAL:
        return Eligibility(reason)
    version = review_integrity.data_version(db, doc)
    submitted = review_integrity.submitted_version(db, doc.id)
    collisions = review_integrity.identity_collisions(db, doc)
    if reason is None:
        if expected is not None and expected != version:
            reason = "stale_version"
        elif submitted is None:
            reason = "version_missing"
        elif submitted != version:
            reason = "version_mismatch"
        elif collisions and not overridden:
            reason = "identity_collision"
    return Eligibility(reason, version, submitted, collisions)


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
            check = _eligibility(db, doc, user)
            pending.append(PendingDocumentOut(
                document_id=doc.id, file_name=doc.original_name, review_queue=doc.review_queue,
                review_status=doc.review_status, blocking=summary.blocking if summary else [],
                warnings=summary.warnings if summary else [],
                document_verdict=summary.document_verdict if summary else None, reviewed_by=sorted(reviewers),
                corrections=corrections,
                eligible=check.reason is None, ineligible_reason=check.reason, data_version=check.version,
                submitted_version=check.submitted,
                identity_collisions=collisions_out(db, user, doc) if check.collisions else [],
                needs_override=check.reason == "identity_collision"))
            continue
        can_reprocess = JOB_RETRY in perms and review.can_reprocess(db, doc)
        reason = _exception_reason(doc) or ("document_type_unknown" if can_reprocess else None)
        if reason is not None:
            job = review.latest_job(db, doc.id)
            exceptions.append(ExceptionDocumentOut(document_id=doc.id, file_name=doc.original_name,
                                                   review_queue=doc.review_queue, review_status=doc.review_status,
                                                   triage_decision=doc.triage_decision, reason=reason,
                                                   job_id=job.id if job else None,
                                                   job_status=job.status if job else None,
                                                   attempt_no=job.attempt_no if job else None,
                                                   error_code=job.error_code if job else None,
                                                   can_retry=(JOB_RETRY in perms and job is not None
                                                              and job.status == jobs.JobStatus.DEAD_LETTER
                                                              and doc.status not in (State.QUARANTINED, State.REJECTED)),
                                                   can_reprocess=can_reprocess))
    return ApprovalSummaryOut(batch_id=batch.id, client_id=batch.client_id, engagement_id=batch.engagement_id,
                              counts=counts, pending=pending, exceptions=exceptions)


def _record_override(db: Session, doc: Document, check: Eligibility, reason: str, user: User, batch: Batch,
                     correlation_id: str) -> None:
    """Lý do nằm trong lịch sử review của hồ sơ; audit chỉ ghi mã định danh, như các sự kiện khác (G4T-95)."""
    case = db.scalar(select(ReviewCase).where(ReviewCase.document_id == doc.id)
                     .order_by(ReviewCase.created_at.desc(), ReviewCase.id.desc()).limit(1))
    change = ReviewChange(review_case_id=case.id, extracted_field_id=None,
                          field_name=review_integrity.IDENTITY_OVERRIDE, old_value=None, new_value=None,
                          reason=reason, actor=user.name)
    db.add(change)
    db.flush()
    add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id,
              action="identity_collision_overridden", actor=user.name, correlation_id=correlation_id,
              data={"batch_id": batch.id, "data_version": check.version, "review_change_id": change.id,
                    "conflicting_document_ids": [c.document.id for c in check.collisions]})


@router.post("/batches/{batch_id}/approve", response_model=BatchDecisionOut)
def approve_batch(batch_id: str, body: ApproveIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Duyệt cả lô (document_ids = null) hoặc một tập hồ sơ. Hồ sơ không đủ điều kiện bị loại, có lý do.

    Chỉ duyệt đúng phiên bản dữ liệu Reviewer đã gửi. Không hồ sơ nào duyệt được -> 409 `nothing_to_approve`, lý do của
    từng hồ sơ nằm trong `details.excluded`.
    """
    batch, _ = _approver_batch(db, user, batch_id, "batch_approved")
    admin = admin_intervention.begin(db, user, batch, DOCUMENT_APPROVE, body.note)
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
    overrides = {item.document_id: item.reason.strip() for item in body.identity_overrides}
    approved: list[tuple[Document, Eligibility]] = []
    for doc in sorted(candidates, key=lambda d: d.id):  # khóa theo thứ tự cố định để không deadlock
        review_integrity.lock_document(db, doc)
    for doc in candidates:
        check = _eligibility(db, doc, user, expected=body.expected_versions.get(doc.id), overridden=doc.id in overrides)
        if check.reason is None:
            approved.append((doc, check))
        else:
            excluded.append({"document_id": doc.id, "reason": check.reason})
    if not approved:
        reject_with_audit(db, ApiError("nothing_to_approve", details={"excluded": excluded}), client_id=batch.client_id, entity_type="batch",
                          entity_id=batch.id, action="batch_approved", actor=user.name,
                          data={"engagement_id": batch.engagement_id, "excluded": excluded})

    cid = add_audit(db, client_id=batch.client_id, entity_type="batch", entity_id=batch.id, action="batch_approved",
                    actor=user.name, data={"engagement_id": batch.engagement_id,
                                           "document_ids": [d.id for d, _ in approved], "excluded": excluded,
                                           "versions": {d.id: check.version for d, check in approved}})
    if admin:
        admin.record(db, batch, user=user, action="batch_approved", correlation_id=cid)
    for doc, check in approved:
        if check.collisions:
            _record_override(db, doc, check, overrides[doc.id], user, batch, cid)
        db.add(ApprovalRecord(client_id=doc.client_id, document_id=doc.id, decision="approved", actor=user.name,
                              reason=(body.note or "").strip() or None))
        review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=None,
                                status=review.APPROVED, reason="manager_approved", correlation_id=cid,
                                data={"batch_id": batch.id, "data_version": check.version})
    row = BatchApproval(client_id=batch.client_id, batch_id=batch.id, engagement_id=batch.engagement_id,
                        decision="approved", document_ids=[d.id for d, _ in approved], excluded=excluded,
                        note=(body.note or "").strip() or None, actor=user.name, correlation_id=cid)
    db.add(row)
    db.commit()
    log_audit(action="batch_approved", outcome="success", entity_type="batch", entity_id=batch.id,
              correlation_id=cid)
    return _decision_out(row)


class RejectIn(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=2000, description="Bắt buộc; Requester thấy lý do này")


def _send_back(db: Session, user: User, batch: Batch, document_ids: list[str], *, to: str, reason: str,
               decision: str, action: str) -> BatchDecisionOut:
    """Trả hồ sơ đang chờ duyệt: `returned` (về Reviewer / Requester) hoặc `rejected` (Reject, về Requester)."""
    admin = admin_intervention.begin(db, user, batch, DOCUMENT_APPROVE, reason)
    docs = _batch_documents(db, batch)
    ids = list(dict.fromkeys(document_ids))
    for doc_id in sorted(set(ids) & docs.keys()):
        review_integrity.lock_document(db, docs[doc_id])
    for doc_id in ids:
        if doc_id not in docs:
            raise ApiError("not_found", document_id=doc_id)
        if docs[doc_id].review_status != review.WAITING_MANAGER_APPROVAL:
            reject_with_audit(db, ApiError("review_not_allowed", document_id=doc_id), client_id=batch.client_id,
                              entity_type="batch", entity_id=batch.id, action=action, actor=user.name,
                              data={"document_id": doc_id})
    reason = reason.strip()
    if not reason:
        raise ApiError("reason_required")
    if to == "reviewer":
        queue, status = review.NEEDS_CORRECTION, review.RETURNED
    else:
        queue, status = None, review.NEEDS_RESUBMISSION
    cid = add_audit(db, client_id=batch.client_id, entity_type="batch", entity_id=batch.id, action=action,
                    actor=user.name, data={"engagement_id": batch.engagement_id, "document_ids": ids,
                                           "to": to, "decision": decision})
    if admin:
        admin.record(db, batch, user=user, action=action, correlation_id=cid)
    for doc_id in ids:
        doc = docs[doc_id]
        db.add(ApprovalRecord(client_id=doc.client_id, document_id=doc.id, decision=decision, actor=user.name,
                              reason=reason))
        # Lý do của Manager nằm trong lịch sử review của hồ sơ để Requester / Reviewer thấy được, không cần
        # quyền xem nhật ký duyệt của cả lô.
        case = ReviewCase(client_id=doc.client_id, document_id=doc.id,
                          status="manager_rejected" if decision == "rejected" else "manager_returned",
                          assigned_to=None)
        db.add(case)
        db.flush()
        db.add(ReviewChange(review_case_id=case.id, extracted_field_id=None, field_name="__manager_note__",
                            old_value=None, new_value=None, reason=reason, actor=user.name))
        review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=queue,
                                status=status, reason=f"manager_{decision}_to_{to}", correlation_id=cid,
                                data={"batch_id": batch.id, "decision": decision})
    row = BatchApproval(client_id=batch.client_id, batch_id=batch.id, engagement_id=batch.engagement_id,
                        decision=decision, document_ids=ids, excluded=[], returned_to=to, note=reason,
                        actor=user.name, correlation_id=cid)
    db.add(row)
    db.commit()
    log_audit(action=action, outcome="success", entity_type="batch", entity_id=batch.id, correlation_id=cid)
    return _decision_out(row)


@router.post("/batches/{batch_id}/return", response_model=BatchDecisionOut)
def return_documents(batch_id: str, body: ReturnIn, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    """Trả hồ sơ đang chờ duyệt về Reviewer (sửa lại) hoặc Requester (gửi lại file). Bắt buộc có lý do."""
    batch, _ = _approver_batch(db, user, batch_id, "batch_returned")
    return _send_back(db, user, batch, body.document_ids, to=body.to, reason=body.reason, decision="returned",
                      action="batch_returned")


@router.post("/batches/{batch_id}/reject", response_model=BatchDecisionOut)
def reject_documents(batch_id: str, body: RejectIn, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    """G4T-105: EM từ chối hồ sơ đang chờ duyệt. Bắt buộc lý do; hồ sơ về Requester (NEEDS_RESUBMISSION) kèm lý do.

    Requester xem kết quả ở `GET /documents/{id}/decision` và xử lý lại qua `POST /documents/{id}/resubmit`.
    Hồ sơ bị từ chối không export được cho tới khi được duyệt lại.
    """
    batch, _ = _approver_batch(db, user, batch_id, "batch_rejected")
    return _send_back(db, user, batch, body.document_ids, to="requester", reason=body.reason,
                      decision="rejected", action="batch_rejected")


@router.get("/batches/{batch_id}/approvals", response_model=list[BatchDecisionOut])
def list_batch_decisions(batch_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Lịch sử duyệt / trả của lô (Manager, Reviewer). Requester không xem danh sách hồ sơ của người khác."""
    batch, perms = batch_for(db, user, batch_id)
    if DOCUMENT_APPROVE not in perms and DOCUMENT_READ not in perms:
        reject_with_audit(db, ApiError("forbidden"), client_id=batch.client_id, entity_type="batch",
                          entity_id=batch.id, action="batch_decisions_viewed", actor=user.name)
    rows = db.scalars(select(BatchApproval).where(BatchApproval.batch_id == batch.id)
                      .order_by(BatchApproval.created_at, BatchApproval.id)).all()
    return [_decision_out(r) for r in rows]


# ---------------------------------------------------------------- G4T-105: EM xem hồ sơ chờ duyệt

class PendingApprovalItemOut(BaseModel):
    document_id: str
    batch_id: str
    client_id: str
    engagement_id: str
    file_name: str
    uploaded_by: str
    review_status: str
    reviewed_by: list[str]


class PendingApprovalListOut(BaseModel):
    total: int
    items: list[PendingApprovalItemOut]


@router.get("/approvals/pending", response_model=PendingApprovalListOut)
def pending_approvals(client_id: str | None = None, engagement_id: str | None = None,
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                      db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Hồ sơ Reviewer đã xác nhận (WAITING_MANAGER_APPROVAL) ở mọi engagement người gọi có quyền duyệt."""
    scopes = [(c, e) for c, e in engagement_scopes(db, user)
              if DOCUMENT_APPROVE in engagement_permissions(user, c, e)
              and (client_id is None or c == client_id) and (engagement_id is None or e == engagement_id)]
    if not scopes:
        return PendingApprovalListOut(total=0, items=[])
    scope = or_(*[and_(Batch.client_id == c, Batch.engagement_id == e) for c, e in scopes])
    rows_q = (select(Document, Submission.batch_id, Batch.client_id, Batch.engagement_id)
              .join(Submission, Submission.document_id == Document.id).join(Batch, Batch.id == Submission.batch_id)
              .where(scope, Document.review_status == review.WAITING_MANAGER_APPROVAL).distinct())
    total = db.scalar(select(func.count()).select_from(rows_q.subquery())) or 0
    rows = db.execute(rows_q.order_by(Document.received_at, Document.id, Submission.batch_id)
                      .limit(limit).offset(offset)).all()
    items = []
    for doc, b_id, c_id, e_id in rows:
        _, reviewers = _people(db, doc.id)
        items.append(PendingApprovalItemOut(document_id=doc.id, batch_id=b_id, client_id=c_id, engagement_id=e_id,
                                            file_name=doc.original_name, uploaded_by=doc.uploaded_by,
                                            review_status=doc.review_status, reviewed_by=sorted(reviewers)))
    return PendingApprovalListOut(total=total, items=items)


# ---------------------------------------------------------------- G4T-105: Requester nhận kết quả và xử lý lại

class DecisionOut(BaseModel):
    decision: str = Field(description="approved | rejected | returned")
    reason: str | None
    actor: str
    decided_at: str | None


class ReturnNoteOut(BaseModel):
    source: str = Field(description="manager | reviewer")
    reason: str
    actor: str
    created_at: str | None


class DocumentDecisionOut(BaseModel):
    document_id: str
    review_status: str | None
    review_queue: str | None
    latest_decision: DecisionOut | None
    decisions: list[DecisionOut]
    return_note: ReturnNoteOut | None = Field(description="Lý do mới nhất hồ sơ bị trả về Requester")
    superseded_by: str | None
    can_resubmit: bool
    can_replace: bool


class ResubmitIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000, description="Requester giải thích đã xử lý gì")
    replacement_document_id: str | None = Field(
        default=None, description="Hồ sơ mới (file đã sửa) do chính Requester upload để thay hồ sơ bị trả")


def _submitters(db: Session, document_id: str) -> set[str]:
    return set(db.scalars(select(Submission.actor).where(Submission.document_id == document_id)))


def _resubmit_options(db: Session, user: User, doc: Document) -> tuple[bool, bool]:
    """(gửi lại chính hồ sơ này, thay bằng hồ sơ khác) cho người gọi."""
    try:
        document_for(db, user, doc.id, DOCUMENT_TRIAGE)
    except ApiError:
        return False, False
    if user.name not in _submitters(db, doc.id) or doc.review_status != review.NEEDS_RESUBMISSION:
        return False, False
    # Requester tự chọn NEEDS_RESUBMISSION lúc tiếp nhận: chỉ thay bằng file mới, không gửi lại chính file cũ.
    return doc.triage_decision in (review.ACCEPT, review.INVALID), True


def _return_note(db: Session, doc: Document) -> ReturnNoteOut | None:
    row = db.execute(select(ReviewChange, ReviewCase.status).join(ReviewCase, ReviewCase.id == ReviewChange.review_case_id)
                     .where(ReviewCase.document_id == doc.id, ReviewChange.extracted_field_id.is_(None),
                            or_(ReviewChange.field_name == "__manager_note__",
                                and_(ReviewChange.field_name == "__review_note__",
                                     ReviewCase.status == review.NEEDS_RESUBMISSION.lower())))
                     .order_by(ReviewChange.created_at.desc(), ReviewChange.id.desc()).limit(1)).first()
    if row is None:
        return None
    change, _ = row
    return ReturnNoteOut(source="manager" if change.field_name == "__manager_note__" else "reviewer",
                         reason=change.reason, actor=change.actor, created_at=_iso(change.created_at))


def _decision_view(db: Session, user: User, doc: Document) -> DocumentDecisionOut:
    records = db.scalars(select(ApprovalRecord).where(ApprovalRecord.document_id == doc.id)
                         .order_by(ApprovalRecord.decided_at, ApprovalRecord.id)).all()
    decisions = [DecisionOut(decision=r.decision, reason=r.reason, actor=r.actor, decided_at=_iso(r.decided_at))
                 for r in records]
    can_resubmit, can_replace = _resubmit_options(db, user, doc)
    return DocumentDecisionOut(
        document_id=doc.id, review_status=doc.review_status, review_queue=doc.review_queue,
        latest_decision=decisions[-1] if decisions else None, decisions=decisions,
        return_note=_return_note(db, doc) if doc.review_status in (review.NEEDS_RESUBMISSION, review.SUPERSEDED)
        else None, superseded_by=doc.superseded_by, can_resubmit=can_resubmit, can_replace=can_replace)


@router.get("/documents/{document_id}/decision", response_model=DocumentDecisionOut)
def document_decision(document_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Kết quả duyệt / từ chối và lý do trả về của một hồ sơ (Requester chỉ thấy hồ sơ mình gửi)."""
    doc = document_for(db, user, document_id)
    return _decision_view(db, user, doc)


@router.post("/documents/{document_id}/resubmit", response_model=DocumentDecisionOut)
def resubmit_document(document_id: str, body: ResubmitIn, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    """Requester xử lý hồ sơ bị trả về (Reject của EM hoặc Reviewer trả về):

    - Không gửi `replacement_document_id`: gửi lại chính hồ sơ này kèm giải thích; hồ sơ về Reviewer
      (queue NEEDS_CORRECTION) để kiểm tra lại rồi mới tới EM. Không đi thẳng tới EM.
    - Gửi `replacement_document_id`: hồ sơ cũ thành SUPERSEDED (không review / duyệt / export nữa) và trỏ sang hồ
      sơ mới; hồ sơ mới đi luồng tiếp nhận bình thường.
    """
    doc = document_for(db, user, document_id)
    review_integrity.lock_document(db, doc)
    action = "document_resubmitted"
    try:
        document_for(db, user, document_id, DOCUMENT_TRIAGE)
        if user.name not in _submitters(db, doc.id) or doc.review_status != review.NEEDS_RESUBMISSION:
            raise ApiError("resubmit_not_allowed", document_id=doc.id)
        if body.replacement_document_id is None and doc.triage_decision not in (review.ACCEPT, review.INVALID):
            raise ApiError("resubmit_not_allowed", document_id=doc.id)
        replacement = None
        if body.replacement_document_id is not None:
            replacement = _replacement_for(db, user, doc, body.replacement_document_id)
    except ApiError as exc:
        if exc.code in ("forbidden", "resubmit_not_allowed", "invalid_replacement"):
            reject_with_audit(db, exc, client_id=doc.client_id, entity_type="document", entity_id=doc.id,
                              action=action, actor=user.name)
        raise
    note = body.note.strip()
    if not note:
        raise ApiError("reason_required")
    cid = add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id, action=action,
                    actor=user.name, data={"mode": "replace" if replacement else "resubmit",
                                           "replacement_document_id": replacement.id if replacement else None})
    case = ReviewCase(client_id=doc.client_id, document_id=doc.id, status="requester_resubmitted", assigned_to=None,
                      closed_at=_now())
    db.add(case)
    db.flush()
    db.add(ReviewChange(review_case_id=case.id, extracted_field_id=None, field_name="__requester_note__",
                        old_value=None, new_value=replacement.id if replacement else None, reason=note,
                        actor=user.name))
    if replacement is not None:
        doc.superseded_by = replacement.id
        review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=None,
                                status=review.SUPERSEDED, reason="requester_replaced", correlation_id=cid,
                                data={"replacement_document_id": replacement.id})
    else:
        review.set_review_state(db, doc, actor=user.name, action="review_status_changed",
                                queue=review.NEEDS_CORRECTION, status=review.IN_REVIEW,
                                reason="requester_resubmitted", correlation_id=cid)
    db.commit()
    log_audit(action=action, outcome="success", entity_type="document", entity_id=doc.id, correlation_id=cid)
    return _decision_view(db, user, doc)


def _replacement_for(db: Session, user: User, old: Document, replacement_id: str) -> Document:
    if replacement_id == old.id:
        raise ApiError("invalid_replacement", document_id=old.id)
    try:
        new = document_for(db, user, replacement_id)
    except ApiError:
        raise ApiError("invalid_replacement", document_id=old.id) from None
    old_scopes = set(db.execute(select(Batch.client_id, Batch.engagement_id).join(Submission, Submission.batch_id == Batch.id)
                                .where(Submission.document_id == old.id, Submission.actor == user.name)).all())
    new_scopes = set(db.execute(select(Batch.client_id, Batch.engagement_id).join(Submission, Submission.batch_id == Batch.id)
                                .where(Submission.document_id == new.id, Submission.actor == user.name)).all())
    if (not old_scopes & new_scopes or new.review_status in review.LOCKED_REVIEW_STATUSES
            or new.superseded_by is not None):
        raise ApiError("invalid_replacement", document_id=old.id)
    return new
