"""API workflow review (G4T-98): triage, queue của Reviewer, sửa trường, lưu nháp, gửi review, tổng hợp.

Phân quyền (ma trận PO 06/12 + mô tả G4T-98):
- Requester: triage hồ sơ do chính mình gửi (`document.triage`).
- Reviewer: đọc, sửa trường, gửi kết quả review (`document.review`).
- Engagement manager: triage; duyệt nằm ở G4T-33.
- Administrator: không mặc nhiên đọc nội dung chứng từ.
Không có quyền đọc -> 404; đọc được nhưng thiếu quyền thao tác -> 403 (ghi audit `denied`).

Audit (G4T-95): triage, đổi queue, sửa trường, gửi review. Audit chỉ ghi mã định danh, tên trường và mã lý do,
không ghi giá trị trường (giá trị cũ/mới nằm trong `review_changes`).
"""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import review
from .audit import add_audit, log_audit, reject_with_audit
from .auth import User, current_user
from .authz import (
    DOCUMENT_READ,
    DOCUMENT_READ_OWN,
    DOCUMENT_REVIEW,
    DOCUMENT_TRIAGE,
    batch_for,
    client_ids_with_access,
    document_for,
    engagement_permissions,
    visible_documents_condition,
)
from .db import get_db
from .domain_models import ExtractedField, ReviewCase, ReviewChange
from .errors import ApiError
from .models import Batch, Document, Submission

router = APIRouter(tags=["review"])

TriageDecision = Literal["ACCEPT", "DUPLICATE", "INVALID", "IRRELEVANT", "NEEDS_RESUBMISSION"]
QueueName = Literal["READY_FOR_REVIEW", "NEEDS_CORRECTION", "PROCESSING_ERROR", "NEEDS_RESUBMISSION", "DONE"]
SubmitOutcome = Literal["WAITING_MANAGER_APPROVAL", "NEEDS_RESUBMISSION", "PROCESSING_RETRY", "MANUAL_INVESTIGATION"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


# ---------------------------------------------------------------- schemas

class TriageIn(BaseModel):
    decision: TriageDecision
    reason: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _reason_for_rejection(self):
        if self.decision != review.ACCEPT and not (self.reason or "").strip():
            raise ValueError("Cần ghi lý do khi không tiếp nhận hồ sơ (reason).")
        return self


class BulkReviewStateIn(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=100)
    action: Literal["DONE", "REOPEN"]

    @model_validator(mode="after")
    def _unique_ids(self):
        if len(set(self.document_ids)) != len(self.document_ids):
            raise ValueError("Danh sách document_ids không được trùng lặp.")
        return self


class FieldCorrectionIn(BaseModel):
    value: str | None = Field(description="Giá trị đúng; null để bỏ lần sửa và dùng lại giá trị trích xuất",
                              max_length=2000)
    reason: str = Field(min_length=1, max_length=1000)


class SubmitReviewIn(BaseModel):
    outcome: SubmitOutcome
    note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _note_when_not_approving(self):
        if self.outcome != review.WAITING_MANAGER_APPROVAL and not (self.note or "").strip():
            raise ValueError("Cần ghi chú (note) khi trả hồ sơ, xử lý lại hoặc chuyển điều tra.")
        return self


class ReviewStateOut(BaseModel):
    document_id: str
    status: str = Field(description="Trạng thái pipeline (G4T-5)")
    triage_decision: str | None
    triage_reason: str | None
    triage_by: str | None
    triage_at: str | None
    review_queue: str | None
    review_status: str | None


class QueueItemOut(ReviewStateOut):
    batch_id: str
    client_id: str
    engagement_id: str
    file_name: str
    mime_type: str
    uploaded_by: str
    received_at: str | None


class QueueListOut(BaseModel):
    queue: str
    total: int
    items: list[QueueItemOut]


class StatusCountsOut(BaseModel):
    total: int
    by_queue: dict[str, int]
    by_review_status: dict[str, int]
    by_triage: dict[str, int]
    by_pipeline_status: dict[str, int]


class BatchReviewStatusOut(StatusCountsOut):
    batch_id: str
    client_id: str
    engagement_id: str
    entity_id: str | None = None
    created_by: str | None = None  # chỉ trả cho người tạo hoặc vai trò đọc toàn bộ
    created_at: str | None = None


class EngagementReviewStatusOut(StatusCountsOut):
    client_id: str
    engagement_id: str
    batches: list[BatchReviewStatusOut]


class ReviewFieldOut(BaseModel):
    id: str
    field_name: str
    raw_value: str | None
    normalized_value: str | None
    corrected_value: str | None
    effective_value: str | None
    corrected_by: str | None
    corrected_at: str | None
    confidence: float | None
    field_status: str
    extraction_method: str
    source_anchor: dict | None


class ValidationOut(BaseModel):
    id: str
    scope: Literal["field", "whole_document"]
    extracted_field_id: str | None = None
    rule_code: str
    status: str
    message: str | None
    details: dict | None = None
    revision: int


class ReviewChangeOut(BaseModel):
    id: str
    review_case_id: str
    extracted_field_id: str | None
    field_name: str
    old_value: str | None
    new_value: str | None
    reason: str
    actor: str
    created_at: str | None


class ReviewDetailOut(ReviewStateOut):
    extraction_run_id: str | None
    extraction_status: str | None
    blocking: list[str]
    warnings: list[str]
    document_verdict: str | None
    can_submit_to_manager: bool
    fields: list[ReviewFieldOut]
    validations: list[ValidationOut]
    changes: list[ReviewChangeOut]


# ---------------------------------------------------------------- helpers

def _state(doc: Document) -> dict:
    return {"document_id": doc.id, "status": doc.status, "triage_decision": doc.triage_decision,
            "triage_reason": doc.triage_reason, "triage_by": doc.triage_by, "triage_at": _iso(doc.triage_at),
            "review_queue": doc.review_queue, "review_status": doc.review_status}


def _deny(db: Session, exc: ApiError, doc: Document, action: str, user: User):
    if exc.code in ("forbidden", "review_not_allowed", "review_blocked"):
        reject_with_audit(db, exc, client_id=doc.client_id, entity_type="document", entity_id=doc.id,
                          action=action, actor=user.name)
    raise exc


def _doc_in_batch(db: Session, user: User, batch: Batch, perms: set[str], document_id: str) -> Document:
    """Tài liệu phải có trong lô và người dùng thấy được nó trong lô này (requester: file mình gửi)."""
    actors = set(db.scalars(select(Submission.actor).where(Submission.batch_id == batch.id,
                                                           Submission.document_id == document_id)))
    doc = db.get(Document, document_id) if actors else None
    if doc is None:
        raise ApiError("not_found")
    if DOCUMENT_READ not in perms and not (DOCUMENT_READ_OWN in perms and user.name in actors):
        raise ApiError("not_found")
    return doc


def _scoped_counts(db: Session, where: list) -> StatusCountsOut:
    docs = (select(Document).join(Submission, Submission.document_id == Document.id)
            .join(Batch, Batch.id == Submission.batch_id)
            .where(*where, Document.status.notin_(("rejected", "quarantined")))
            .distinct().subquery())

    def by(col) -> dict[str, int]:
        rows = db.execute(select(col, func.count()).select_from(docs).group_by(col)).all()
        return {(key if key is not None else "NONE"): count for key, count in rows}

    total = db.scalar(select(func.count()).select_from(docs)) or 0
    return StatusCountsOut(total=total, by_queue=by(docs.c.review_queue), by_review_status=by(docs.c.review_status),
                           by_triage=by(docs.c.triage_decision), by_pipeline_status=by(docs.c.status))


def _batch_scope(user: User, batch: Batch, perms: set[str]) -> list:
    where = [Submission.batch_id == batch.id]
    if DOCUMENT_READ not in perms:
        where.append(Submission.actor == user.name)
    return where


def _open_case(db: Session, doc: Document, user: User) -> ReviewCase:
    case = db.scalar(select(ReviewCase).where(ReviewCase.document_id == doc.id, ReviewCase.closed_at.is_(None))
                     .order_by(ReviewCase.created_at.desc()).limit(1))
    if case is None:
        case = ReviewCase(client_id=doc.client_id, document_id=doc.id, status="in_review", assigned_to=user.name)
        db.add(case)
        db.flush()
    return case


def _require_reviewable(doc: Document) -> None:
    if doc.status in ("rejected", "quarantined"):
        raise ApiError("review_not_allowed", document_id=doc.id)
    if doc.review_status in review.LOCKED_REVIEW_STATUSES or doc.triage_decision in review.NO_QUEUE_TRIAGE:
        raise ApiError("review_not_allowed", document_id=doc.id)


def review_detail(db: Session, doc: Document) -> ReviewDetailOut:
    run = review.latest_run(db, doc.id)
    fields, validations, summary = [], [], None
    if run is not None:
        fields = review.run_fields(db, run)
        summary = review.summarize_validation(db, doc, run)
        validations = [
            ValidationOut(id=v.id, scope="field", extracted_field_id=v.extracted_field_id, rule_code=v.rule_code,
                          status=v.status, message=v.message, revision=v.revision,
                          details={"expected_value": v.expected_value, "actual_value": v.actual_value})
            for v in review.current_field_validations(db, run)
        ] + [
            ValidationOut(id=v.id, scope="whole_document", rule_code=v.rule_code, status=v.status, message=v.message,
                          details=v.details, revision=v.revision)
            for v in review.current_document_validations(db, doc.id, run)
        ]
    changes = db.execute(select(ReviewChange).join(ReviewCase, ReviewCase.id == ReviewChange.review_case_id)
                         .where(ReviewCase.document_id == doc.id)
                         .order_by(ReviewChange.created_at, ReviewChange.id)).scalars().all()
    blocked = summary is None or bool(summary.blocking) or doc.review_queue in (None, review.PROCESSING_ERROR)
    return ReviewDetailOut(
        **_state(doc),
        extraction_run_id=run.id if run else None, extraction_status=run.status if run else None,
        blocking=summary.blocking if summary else [], warnings=summary.warnings if summary else [],
        document_verdict=summary.document_verdict if summary else None,
        can_submit_to_manager=not blocked and doc.review_status not in review.LOCKED_REVIEW_STATUSES,
        fields=[ReviewFieldOut(
            id=f.id, field_name=f.field_name, raw_value=f.raw_value, normalized_value=f.normalized_value,
            corrected_value=f.corrected_value, effective_value=review.effective_value(f), corrected_by=f.corrected_by,
            corrected_at=_iso(f.corrected_at), confidence=float(f.confidence) if f.confidence is not None else None,
            field_status=f.field_status, extraction_method=f.extraction_method, source_anchor=f.source_anchor)
            for f in fields],
        validations=validations,
        changes=[ReviewChangeOut(id=c.id, review_case_id=c.review_case_id, extracted_field_id=c.extracted_field_id,
                                 field_name=c.field_name, old_value=c.old_value, new_value=c.new_value,
                                 reason=c.reason, actor=c.actor, created_at=_iso(c.created_at)) for c in changes],
    )


# ---------------------------------------------------------------- triage

@router.post("/batches/{batch_id}/documents/{document_id}/triage", response_model=ReviewStateOut)
def triage_document(batch_id: str, document_id: str, body: TriageIn, db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    """Requester (hoặc Manager) ghi quyết định tiếp nhận. Không phải ACCEPT thì bắt buộc có lý do."""
    batch, perms = batch_for(db, user, batch_id)
    doc = _doc_in_batch(db, user, batch, perms, document_id)
    try:
        if doc.status in ("rejected", "quarantined"):
            raise ApiError("review_not_allowed", document_id=doc.id)
        if DOCUMENT_TRIAGE not in perms:
            raise ApiError("forbidden", document_id=doc.id)
        if doc.review_status in review.LOCKED_REVIEW_STATUSES:
            raise ApiError("review_not_allowed", document_id=doc.id)
    except ApiError as exc:
        _deny(db, exc, doc, "document_triaged", user)
    before = doc.triage_decision
    doc.triage_decision, doc.triage_by, doc.triage_at = body.decision, user.name, _now()
    doc.triage_reason = (body.reason or "").strip() or None
    cid = add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id,
                    action="document_triaged", actor=user.name,
                    data={"batch_id": batch.id, "engagement_id": batch.engagement_id,
                          "before": before, "after": body.decision})
    review.apply_routing(db, doc, actor=user.name, correlation_id=cid)
    db.commit()
    log_audit(action="document_triaged", outcome="success", entity_type="document", entity_id=doc.id,
              correlation_id=cid)
    return ReviewStateOut(**_state(doc))


# ---------------------------------------------------------------- tổng hợp và queue

@router.get("/batches/{batch_id}/review-status", response_model=BatchReviewStatusOut)
def batch_review_status(batch_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Số hồ sơ theo queue, trạng thái review, triage và trạng thái pipeline trong lô."""
    batch, perms = batch_for(db, user, batch_id)
    counts = _scoped_counts(db, _batch_scope(user, batch, perms))
    # Requester không thấy tên người dùng khác: chỉ lộ người tạo khi là chính mình hoặc có quyền đọc toàn bộ.
    creator = batch.created_by if DOCUMENT_READ in perms or batch.created_by == user.name else None
    return BatchReviewStatusOut(batch_id=batch.id, client_id=batch.client_id, engagement_id=batch.engagement_id,
                                entity_id=batch.entity_id, created_by=creator, created_at=_iso(batch.created_at),
                                **counts.model_dump())


@router.get("/clients/{client_id}/engagements/{engagement_id}/review-status",
            response_model=EngagementReviewStatusOut)
def engagement_review_status(client_id: str, engagement_id: str, db: Session = Depends(get_db),
                             user: User = Depends(current_user)):
    perms = engagement_permissions(user, client_id, engagement_id)
    if not perms:
        raise ApiError("not_found")
    batches = db.scalars(select(Batch).where(Batch.client_id == client_id, Batch.engagement_id == engagement_id)
                         .order_by(Batch.created_at)).all()
    where = [Batch.client_id == client_id, Batch.engagement_id == engagement_id]
    if DOCUMENT_READ not in perms:
        where.append(Submission.actor == user.name)
    total = _scoped_counts(db, where)
    per_batch = [BatchReviewStatusOut(batch_id=b.id, client_id=b.client_id, engagement_id=b.engagement_id,
                                      entity_id=b.entity_id,
                                      **_scoped_counts(db, _batch_scope(user, b, perms)).model_dump())
                 for b in batches]
    return EngagementReviewStatusOut(client_id=client_id, engagement_id=engagement_id, batches=per_batch,
                                     **total.model_dump())


@router.get("/review-queues", response_model=QueueListOut)
def list_all_review_queues(client_id: str | None = None, engagement_id: str | None = None,
                           batch_id: str | None = None, limit: int = Query(50, ge=1, le=200),
                           offset: int = Query(0, ge=0), db: Session = Depends(get_db),
                           user: User = Depends(current_user)):
    """Tất cả queue đang chờ Reviewer; không bao gồm DONE."""
    if client_id and client_id not in client_ids_with_access(user):
        raise ApiError("not_found")
    if batch_id:
        batch_for(db, user, batch_id)
    where = [
        visible_documents_condition(user),
        Document.status.notin_(("rejected", "quarantined")),
        Document.review_queue.in_(review.QUEUES),
    ]
    if client_id:
        where.append(Batch.client_id == client_id)
    if engagement_id:
        where.append(Batch.engagement_id == engagement_id)
    if batch_id:
        where.append(Submission.batch_id == batch_id)
    rows_q = (select(Document, Submission.batch_id, Batch.client_id, Batch.engagement_id)
              .join(Submission, Submission.document_id == Document.id).join(Batch, Batch.id == Submission.batch_id)
              .where(*where).distinct())
    total = db.scalar(select(func.count()).select_from(rows_q.subquery())) or 0
    rows = db.execute(rows_q.order_by(Document.received_at, Document.id, Submission.batch_id)
                      .limit(limit).offset(offset)).all()
    return QueueListOut(queue="ALL", total=total, items=[QueueItemOut(
        **_state(doc), batch_id=b_id, client_id=c_id, engagement_id=e_id, file_name=doc.original_name,
        mime_type=doc.mime_type, uploaded_by=doc.uploaded_by, received_at=_iso(doc.received_at))
        for doc, b_id, c_id, e_id in rows])


@router.get("/review-queues/{queue}", response_model=QueueListOut)
def list_queue(queue: QueueName, client_id: str | None = None, engagement_id: str | None = None,
               batch_id: str | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
               db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Danh sách hồ sơ trong một queue, chỉ trong phạm vi người dùng được xem.

    NEEDS_RESUBMISSION là danh sách trả về Requester (theo `review_status`), không phải queue của Reviewer.
    """
    # Lọc theo khách hàng / lô mà người gọi không được xem -> 404, giống như ID không tồn tại
    if client_id and client_id not in client_ids_with_access(user):
        raise ApiError("not_found")
    if batch_id:
        batch_for(db, user, batch_id)
    where = [
        visible_documents_condition(user),
        Document.status.notin_(("rejected", "quarantined")),
    ]
    if queue == review.NEEDS_RESUBMISSION:
        where.append(Document.review_status == review.NEEDS_RESUBMISSION)
    elif queue == review.DONE:
        where.append(Document.review_status == review.DONE)
    else:
        where.append(Document.review_queue == queue)
    if client_id:
        where.append(Batch.client_id == client_id)
    if engagement_id:
        where.append(Batch.engagement_id == engagement_id)
    if batch_id:
        where.append(Submission.batch_id == batch_id)
    rows_q = (select(Document, Submission.batch_id, Batch.client_id, Batch.engagement_id)
              .join(Submission, Submission.document_id == Document.id).join(Batch, Batch.id == Submission.batch_id)
              .where(*where).distinct())
    total = db.scalar(select(func.count()).select_from(rows_q.subquery())) or 0
    rows = db.execute(rows_q.order_by(Document.received_at, Document.id, Submission.batch_id)
                      .limit(limit).offset(offset)).all()
    return QueueListOut(queue=queue, total=total, items=[QueueItemOut(
        **_state(doc), batch_id=b_id, client_id=c_id, engagement_id=e_id, file_name=doc.original_name,
        mime_type=doc.mime_type, uploaded_by=doc.uploaded_by, received_at=_iso(doc.received_at))
        for doc, b_id, c_id, e_id in rows])


# ---------------------------------------------------------------- màn hình Reviewer

@router.get("/documents/{document_id}/review", response_model=ReviewDetailOut)
def get_review(document_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Kết quả trích xuất (gốc, đã sửa), độ tin cậy, validation hiện tại và lịch sử sửa của hồ sơ."""
    doc = document_for(db, user, document_id)
    return review_detail(db, doc)


@router.patch("/documents/{document_id}/fields/{field_id}", response_model=ReviewDetailOut)
def correct_field(document_id: str, field_id: str, body: FieldCorrectionIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Lưu nháp một lần sửa: giữ giá trị trích xuất gốc, ghi lịch sử, chạy lại kiểm tra G4T-29/G4T-30."""
    doc = document_for(db, user, document_id)
    run = review.latest_run(db, doc.id)
    field = db.get(ExtractedField, field_id)
    if run is None or field is None or field.extraction_run_id != run.id:
        raise ApiError("not_found")
    try:
        document_for(db, user, document_id, DOCUMENT_REVIEW)
        _require_reviewable(doc)
    except ApiError as exc:
        _deny(db, exc, doc, "field_corrected", user)
    value = body.value.strip() if body.value is not None else None
    case = _open_case(db, doc, user)
    change = ReviewChange(review_case_id=case.id, extracted_field_id=field.id, field_name=field.field_name,
                          old_value=review.effective_value(field), new_value=value if value is not None else
                          field.normalized_value, reason=body.reason.strip(), actor=user.name)
    db.add(change)
    field.corrected_value = value
    field.corrected_by, field.corrected_at = (user.name, _now()) if value is not None else (None, None)
    db.flush()
    revision = review.revalidate(db, doc, run)
    cid = add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id, action="field_corrected",
                    actor=user.name, data={"extracted_field_id": field.id, "field_name": field.field_name,
                                           "review_change_id": change.id, "validation_revision": revision})
    review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=doc.review_queue,
                            status=review.IN_REVIEW, reason="draft_saved", correlation_id=cid)
    review.apply_routing(db, doc, actor=user.name, correlation_id=cid)
    db.commit()
    log_audit(action="field_corrected", outcome="success", entity_type="document", entity_id=doc.id,
              correlation_id=cid)
    return review_detail(db, doc)


@router.post("/documents/{document_id}/submit-review", response_model=ReviewDetailOut)
def submit_review(document_id: str, body: SubmitReviewIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Gửi kết quả review. Gửi Manager chỉ khi không còn kiểm tra chặn và hồ sơ không ở PROCESSING_ERROR."""
    doc = document_for(db, user, document_id)
    run = review.latest_run(db, doc.id)
    try:
        document_for(db, user, document_id, DOCUMENT_REVIEW)
        _require_reviewable(doc)
        if body.outcome == review.WAITING_MANAGER_APPROVAL:
            summary = review.summarize_validation(db, doc, run) if run is not None else None
            if summary is None or summary.blocking or doc.review_queue in (None, review.PROCESSING_ERROR):
                raise ApiError("review_blocked", document_id=doc.id)
    except ApiError as exc:
        _deny(db, exc, doc, "review_submitted", user)

    queue = {review.WAITING_MANAGER_APPROVAL: None, review.NEEDS_RESUBMISSION: None,
             review.PROCESSING_RETRY: review.PROCESSING_ERROR}.get(body.outcome, doc.review_queue)
    case = _open_case(db, doc, user)
    case.status, case.closed_at = body.outcome.lower(), _now()
    cid = add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id, action="review_submitted",
                    actor=user.name, data={"outcome": body.outcome, "review_case_id": case.id,
                                           "has_note": bool((body.note or "").strip())})
    if body.note and body.note.strip():
        db.add(ReviewChange(review_case_id=case.id, extracted_field_id=None, field_name="__review_note__",
                            old_value=None, new_value=None, reason=body.note.strip(), actor=user.name))
    review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=queue,
                            status=body.outcome, reason=f"review_{body.outcome.lower()}", correlation_id=cid)
    db.commit()
    log_audit(action="review_submitted", outcome="success", entity_type="document", entity_id=doc.id,
              correlation_id=cid)
    return review_detail(db, doc)
@router.post("/review-documents/bulk-state")
def bulk_review_state(body: BulkReviewStateIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Reviewer đánh dấu Done hoặc mở lại các hồ sơ Done để kiểm tra lần cuối."""
    docs = [document_for(db, user, document_id, DOCUMENT_REVIEW) for document_id in body.document_ids]
    # Validate toàn bộ trước khi ghi để tránh cập nhật một phần danh sách.
    for doc in docs:
        if doc.status in ("rejected", "quarantined") or doc.review_status in review.LOCKED_REVIEW_STATUSES:
            raise ApiError("review_not_allowed", document_id=doc.id)
        if body.action == "DONE":
            if doc.review_queue not in (review.READY_FOR_REVIEW, review.NEEDS_CORRECTION):
                raise ApiError("review_not_allowed", document_id=doc.id)
            run = review.latest_run(db, doc.id)
            summary = review.summarize_validation(db, doc, run) if run is not None else None
            if summary is None or not summary.clean:
                raise ApiError("review_blocked", document_id=doc.id)
        elif doc.review_status != review.DONE:
            raise ApiError("review_not_allowed", document_id=doc.id)
    for doc in docs:
        if body.action == "DONE":
            review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=None, status=review.DONE, reason="reviewer_marked_done")
        else:
            queue, reason = review.compute_queue(db, doc)
            review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=queue, status=None, reason="reviewer_reopened:" + reason)
    db.commit()
    return {"updated": len(docs), "action": body.action, "document_ids": body.document_ids}