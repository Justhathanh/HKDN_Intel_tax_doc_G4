"""API workflow review (G4T-98): triage, queue của Reviewer, sửa trường, lưu nháp, gửi review, tổng hợp.

Phân quyền (ma trận PO 06/12 + mô tả G4T-98):
- Requester: triage hồ sơ do chính mình gửi (`document.triage`).
- Reviewer: đọc, sửa trường, gửi kết quả review (`document.review`).
- Engagement manager: đọc và phê duyệt; không tiếp nhận hoặc triage chứng từ.
- Administrator: can thiệp khi có sự cố, bắt buộc lý do và có audit riêng (`admin_intervention.py`).
Không có quyền đọc -> 404; đọc được nhưng thiếu quyền thao tác -> 403 (ghi audit `denied`).

Audit (G4T-95): triage, đổi queue, sửa trường, gửi review. Audit chỉ ghi mã định danh, tên trường và mã lý do,
không ghi giá trị trường (giá trị cũ/mới nằm trong `review_changes`).
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Body, Depends, Query, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import admin_intervention, review, review_integrity
from .audit import add_audit, log_audit, reject_with_audit
from .auth import User, current_user
from .authz import (
    DOCUMENT_READ,
    DOCUMENT_READ_OWN,
    DOCUMENT_REVIEW,
    DOCUMENT_TRIAGE,
    JOB_RETRY,
    batch_for,
    client_ids_with_access,
    document_for,
    engagement_permissions,
    engagement_scopes,
    visible_documents_condition,
)
from .db import get_db
from .domain_models import AuditLog, ExtractedField, ExtractionRun, ReviewCase, ReviewChange
from .errors import ApiError
from .field_types import InvalidValue, field_kind, normalize_correction
from .models import Batch, Document, Submission

router = APIRouter(tags=["review"])

TriageDecision = Literal["ACCEPT", "DUPLICATE", "INVALID", "IRRELEVANT", "NEEDS_RESUBMISSION"]
QueueName = Literal["READY_FOR_REVIEW", "NEEDS_CORRECTION", "PROCESSING_ERROR", "NEEDS_RESUBMISSION"]
ReviewStatusFilter = Literal["NONE", "IN_REVIEW", "RETURNED", "NEEDS_RESUBMISSION", "PROCESSING_RETRY",
                             "MANUAL_INVESTIGATION"]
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

class FieldIssueIn(BaseModel):
    field_name: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=500)


class TriageIn(BaseModel):
    decision: TriageDecision
    reason: str | None = Field(default=None, max_length=1000)
    field_issues: list[FieldIssueIn] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _reason_for_decision(self):
        if self.decision == review.INVALID:
            if not self.field_issues:
                raise ValueError("Chọn ít nhất một trường sai và ghi lý do cho từng trường.")
            if any(not item.field_name.strip() or not item.reason.strip() for item in self.field_issues):
                raise ValueError("field_name và lý do không được để trống.")
            names = [item.field_name.strip() for item in self.field_issues]
            if len(names) != len(set(names)):
                raise ValueError("Không được chọn trùng field_name.")
        elif self.decision != review.ACCEPT and not (self.reason or "").strip():
            raise ValueError("Cần ghi lý do cho quyết định này.")
        return self


class BatchSubmitIn(BaseModel):
    document_ids: list[str]
    reason: str | None = None


class BatchSubmitItemOut(BaseModel):
    document_id: str
    status: Literal["accepted", "rejected"]
    reason: str | None = None
    review_status: str | None = None


class BatchSubmitOut(BaseModel):
    batch_id: str
    accepted_count: int
    rejected_count: int
    results: list[BatchSubmitItemOut]


class FieldCorrectionIn(BaseModel):
    value: str | None = Field(description="Giá trị đúng; null để bỏ lần sửa và dùng lại giá trị trích xuất",
                              max_length=2000)
    reason: str = Field(min_length=1, max_length=1000)


class ReadyForReviewIn(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


class ReprocessIn(BaseModel):
    reason: str | None = Field(default=None, max_length=1000, description="Bắt buộc khi Administrator can thiệp")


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
    submitted_by: list[str] = Field(description="Requester đã gửi hồ sơ này trong lô (người gọi được xem)")
    assigned_to: str | None = Field(description="Reviewer xử lý gần nhất; null = chưa ai nhận")
    document_type: str = Field(description="Loại chứng từ của lần trích xuất mới nhất; unknown nếu chưa xác định")
    received_at: str | None

    queue_entered_at: str | None = None
    queue_wait_seconds: int | None = None


class QueueFilterOptionsOut(BaseModel):
    """Giá trị đang có trong queue để dựng bộ lọc; chỉ tính hồ sơ người gọi được xem."""
    requesters: list[str]
    assignees: list[str]
    document_types: list[str]
    review_statuses: list[str]


class QueueListOut(BaseModel):
    queue: str
    total: int
    items: list[QueueItemOut]
    filter_options: QueueFilterOptionsOut | None = Field(default=None, description="Chỉ có khi include_options=true")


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


class EngagementReviewStatusOut(StatusCountsOut):
    client_id: str
    engagement_id: str
    batches: list[BatchReviewStatusOut]


class ReviewFieldOut(BaseModel):
    id: str
    field_name: str
    raw_value: str | None = Field(description="Chuỗi đọc được từ chứng từ (XML / OCR), không bao giờ bị ghi đè")
    normalized_value: str | None
    original_value: str | None = Field(description="Giá trị trích xuất ban đầu (đã chuẩn hóa), trước mọi lần sửa")
    corrected_value: str | None
    effective_value: str | None
    corrected_by: str | None
    corrected_at: str | None
    correction_reason: str | None
    value_kind: str = Field(description="decimal | date | tax_id | code | text: kiểu được kiểm khi Reviewer sửa")
    requester_issue: str | None = Field(description="Lý do Requester đánh dấu trường này sai lúc tiếp nhận")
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


class RequesterNoteOut(BaseModel):
    source: Literal["triage", "resubmit"]
    note: str
    actor: str | None
    created_at: str | None


class IdentityCollisionOut(BaseModel):
    document_id: str | None = Field(description="null khi người gọi không được xem chứng từ kia")
    file_name: str | None
    review_status: str | None
    same_amount: bool | None = Field(description="Tổng tiền hai chứng từ có bằng nhau; null = không so được")


class ReviewDetailOut(ReviewStateOut):
    requester_notes: list[RequesterNoteOut] = Field(description="Ghi chú của Requester: lúc tiếp nhận và lúc gửi lại")
    flagged_fields: list[str] = Field(description="Các trường Requester đánh dấu cần kiểm tra")
    extraction_run_id: str | None
    extraction_status: str | None
    document_type: str | None
    blocking: list[str]
    warnings: list[str]
    document_verdict: str | None
    can_submit_to_manager: bool
    fields: list[ReviewFieldOut]
    validations: list[ValidationOut]
    changes: list[ReviewChangeOut]
    data_version: str | None = Field(description="Mã băm dữ liệu hiện tại (bản gốc, lần trích xuất, giá trị hiệu lực)")
    submitted_version: str | None = Field(description="Mã băm dữ liệu lúc Reviewer gửi Manager lần gần nhất")
    identity_collisions: list[IdentityCollisionOut] = Field(
        description="Chứng từ khác có cùng MST người bán, ký hiệu và số hóa đơn")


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
            .join(Batch, Batch.id == Submission.batch_id).where(*where).distinct().subquery())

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
    elif case.assigned_to is None:
        case.assigned_to = user.name
    return case


def _require_reviewable(doc: Document) -> None:
    if doc.review_status in review.LOCKED_REVIEW_STATUSES or doc.triage_decision in review.NO_QUEUE_TRIAGE:
        raise ApiError("review_not_allowed", document_id=doc.id)


def _require_requester_decision(doc: Document) -> None:
    if doc.triage_decision not in (review.ACCEPT, review.INVALID):
        raise ApiError("review_not_allowed", document_id=doc.id)


def collisions_out(db: Session, user: User, doc: Document) -> list[IdentityCollisionOut]:
    """Xung đột định danh; chứng từ ngoài phạm vi người gọi chỉ báo là có, không lộ mã hay tên file."""
    out = []
    for collision in review_integrity.identity_collisions(db, doc):
        other = collision.document
        try:
            document_for(db, user, other.id)
        except ApiError:
            out.append(IdentityCollisionOut(document_id=None, file_name=None, review_status=None, same_amount=None))
            continue
        out.append(IdentityCollisionOut(document_id=other.id, file_name=other.original_name,
                                        review_status=other.review_status, same_amount=collision.same_amount))
    return out


def review_detail(db: Session, doc: Document, user: User) -> ReviewDetailOut:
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
    job = review.latest_job(db, doc.id)
    blocked = (
        summary is None
        or bool(summary.blocking)
        or bool(summary.warnings)
        or summary.document_verdict not in ("passed", "not_checked")
        or doc.review_queue != review.READY_FOR_REVIEW
        or doc.triage_decision not in (review.ACCEPT, review.INVALID)
        or job is None
        or job.status != review.jobs.JobStatus.SUCCEEDED
        or run is None
        or not (
            run.status == "succeeded"
            or (
                run.status == "needs_review"
                and doc.triage_decision == review.INVALID
            )
        )
        or not any(f.field_name != "page_text" for f in fields)
    )
    issues = {i["field_name"]: i["reason"] for i in json.loads(doc.triage_field_issues or "[]")}
    notes = []
    if doc.triage_reason:
        notes.append(RequesterNoteOut(source="triage", note=doc.triage_reason, actor=doc.triage_by,
                                      created_at=_iso(doc.triage_at)))
    notes += [RequesterNoteOut(source="resubmit", note=c.reason, actor=c.actor, created_at=_iso(c.created_at))
              for c in changes if c.field_name == "__requester_note__"]
    # Keep the full eligibility predicate above so the UI matches the API submit gate.
    return ReviewDetailOut(
        **_state(doc),
        requester_notes=notes, flagged_fields=sorted(issues),
        extraction_run_id=run.id if run else None, extraction_status=run.status if run else None,
        document_type=(run.metadata_json or {}).get("document_type") if run else None,
        blocking=summary.blocking if summary else [], warnings=summary.warnings if summary else [],
        document_verdict=summary.document_verdict if summary else None,
        can_submit_to_manager=not blocked and doc.review_status not in review.LOCKED_REVIEW_STATUSES,
        fields=[ReviewFieldOut(
            id=f.id, field_name=f.field_name, raw_value=f.raw_value, normalized_value=f.normalized_value,
            original_value=f.normalized_value,
            corrected_value=f.corrected_value, effective_value=review.effective_value(f), corrected_by=f.corrected_by,
            corrected_at=_iso(f.corrected_at), correction_reason=f.correction_reason,
            value_kind=field_kind(f.field_name), requester_issue=issues.get(f.field_name), confidence=float(f.confidence) if f.confidence is not None else None,
            field_status=f.field_status, extraction_method=f.extraction_method, source_anchor=f.source_anchor)
            for f in fields],
        validations=validations,
        changes=[ReviewChangeOut(id=c.id, review_case_id=c.review_case_id, extracted_field_id=c.extracted_field_id,
                                 field_name=c.field_name, old_value=c.old_value, new_value=c.new_value,
                                 reason=c.reason, actor=c.actor, created_at=_iso(c.created_at)) for c in changes
                 if c.field_name != review_integrity.SUBMITTED_VERSION],
        data_version=review_integrity.data_version(db, doc, run),
        submitted_version=review_integrity.submitted_version(db, doc.id),
        identity_collisions=collisions_out(db, user, doc),
    )


# ---------------------------------------------------------------- triage

@router.post("/batches/{batch_id}/documents/{document_id}/triage", response_model=ReviewStateOut)
def triage_document(batch_id: str, document_id: str, body: TriageIn, db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    """Requester (hoặc Manager) ghi quyết định tiếp nhận. Không phải ACCEPT thì bắt buộc có lý do."""
    batch, perms = batch_for(db, user, batch_id)
    doc = _doc_in_batch(db, user, batch, perms, document_id)
    try:
        if DOCUMENT_TRIAGE not in perms:
            raise ApiError("forbidden", document_id=doc.id)
        if doc.triage_decision is not None or doc.review_status in review.LOCKED_REVIEW_STATUSES:
            raise ApiError("review_not_allowed", document_id=doc.id)
    except ApiError as exc:
        _deny(db, exc, doc, "document_triaged", user)
    before = doc.triage_decision
    if body.decision in (review.ACCEPT, review.INVALID):
        job = review.latest_job(db, doc.id)
        run = review.latest_run(db, doc.id)
        fields = review.run_fields(db, run) if run is not None else []
        if (job is None or job.status != review.jobs.JobStatus.SUCCEEDED or run is None
                or run.status not in ({"succeeded"} if body.decision == review.ACCEPT else {"succeeded", "needs_review"})
                or not any(field.field_name != "page_text" for field in fields)):
            raise ApiError("review_blocked", document_id=doc.id)
        if body.decision == review.ACCEPT:
            summary = review.summarize_validation(db, doc, run)
            if summary.blocking or summary.warnings:
                raise ApiError("review_blocked", document_id=doc.id)
        available_names = {field.field_name for field in fields if field.field_name != "page_text"}
        unknown_names = sorted({item.field_name.strip() for item in body.field_issues} - available_names)
        if unknown_names:
            raise ApiError("review_blocked", document_id=doc.id)

    doc.triage_decision, doc.triage_by, doc.triage_at = body.decision, user.name, _now()
    issues = [{"field_name": item.field_name.strip(), "reason": item.reason.strip()} for item in body.field_issues]
    doc.triage_field_issues = json.dumps(issues, ensure_ascii=False) if issues else None
    if body.decision == review.INVALID:
        doc.triage_reason = "Sai dữ liệu:\n" + "\n".join(
            f"- {item.field_name.strip()}: {item.reason.strip()}" for item in body.field_issues
        )
    else:
        doc.triage_reason = (body.reason or "").strip() or None
    cid = add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id,
                    action="document_triaged", actor=user.name,
                    data={"batch_id": batch.id, "engagement_id": batch.engagement_id,
                          "before": before, "after": body.decision,
                          "flagged_fields": [item.field_name.strip() for item in body.field_issues]})
    review.apply_routing(db, doc, actor=user.name, correlation_id=cid)
    db.commit()
    log_audit(action="document_triaged", outcome="success", entity_type="document", entity_id=doc.id,
              correlation_id=cid)
    return ReviewStateOut(**_state(doc))


@router.post("/batches/{batch_id}/documents/{document_id}/triage/restore", response_model=ReviewStateOut)
def restore_document_triage(
    batch_id: str,
    document_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Requester khôi phục quyết định DUPLICATE/IRRELEVANT bị chọn nhầm."""
    batch, perms = batch_for(db, user, batch_id)
    doc = _doc_in_batch(db, user, batch, perms, document_id)

    try:
        if DOCUMENT_TRIAGE not in perms:
            raise ApiError("forbidden", document_id=doc.id)

        if doc.triage_decision not in (review.DUPLICATE, review.IRRELEVANT):
            raise ApiError("review_not_allowed", document_id=doc.id)

        # Chỉ khôi phục khi tài liệu chưa đi vào bất kỳ bước Reviewer/Manager nào.
        if doc.review_queue is not None or doc.review_status is not None:
            raise ApiError("review_not_allowed", document_id=doc.id)

        existing_case = db.scalar(
            select(ReviewCase.id)
            .where(ReviewCase.document_id == doc.id)
            .limit(1)
        )
        if existing_case is not None:
            raise ApiError("review_not_allowed", document_id=doc.id)

    except ApiError as exc:
        _deny(db, exc, doc, "document_triage_restored", user)

    previous = {
        "decision": doc.triage_decision,
        "reason": doc.triage_reason,
        "by": doc.triage_by,
        "at": _iso(doc.triage_at),
        "field_issues": doc.triage_field_issues,
    }

    # Xóa trạng thái triage hiện tại; audit vẫn giữ quyết định cũ.
    doc.triage_decision = None
    doc.triage_reason = None
    doc.triage_by = None
    doc.triage_at = None
    doc.triage_field_issues = None

    cid = add_audit(
        db,
        client_id=doc.client_id,
        entity_type="document",
        entity_id=doc.id,
        action="document_triage_restored",
        actor=user.name,
        data={
            "batch_id": batch.id,
            "engagement_id": batch.engagement_id,
            "previous_triage": previous,
            "restored_to": "awaiting_requester_decision",
        },
    )

    # Không tự chuyển sang Reviewer. Requester phải xác nhận lại.
    review.apply_routing(
        db,
        doc,
        actor=user.name,
        correlation_id=cid,
    )

    db.commit()

    log_audit(
        action="document_triage_restored",
        outcome="success",
        entity_type="document",
        entity_id=doc.id,
        correlation_id=cid,
    )

    return ReviewStateOut(**_state(doc))

@router.post("/batches/{batch_id}/documents/submit", response_model=BatchSubmitOut)
def batch_submit_documents(
    batch_id: str,
    body: BatchSubmitIn,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Requester chọn nhiều chứng từ đủ điều kiện trong batch và gửi sang Reviewer hàng loạt."""
    batch, perms = batch_for(db, user, batch_id)
    if DOCUMENT_TRIAGE not in perms:
        raise ApiError("forbidden")

    results: list[BatchSubmitItemOut] = []
    accepted_count = 0
    rejected_count = 0
    seen: set[str] = set()

    for document_id in body.document_ids:
        if document_id in seen:
            continue
        seen.add(document_id)

        try:
            doc = _doc_in_batch(db, user, batch, perms, document_id)
        except ApiError:
            rejected_count += 1
            results.append(BatchSubmitItemOut(
                document_id=document_id,
                status="rejected",
                reason="document_not_found_in_batch",
            ))
            continue

        # 1. Kiểm tra trạng thái khóa hoặc đã triage
        if doc.triage_decision is not None or doc.review_status in review.LOCKED_REVIEW_STATUSES:
            rejected_count += 1
            results.append(BatchSubmitItemOut(
                document_id=doc.id,
                status="rejected",
                reason="review_not_allowed",
                review_status=doc.review_status,
            ))
            continue

        # 2. Kiểm tra điều kiện job, run, fields và validation giống hệt triage ACCEPT
        job = review.latest_job(db, doc.id)
        run = review.latest_run(db, doc.id)
        fields = review.run_fields(db, run) if run is not None else []
        if (
            job is None
            or job.status != review.jobs.JobStatus.SUCCEEDED
            or run is None
            or run.status != "succeeded"
            or not any(field.field_name != "page_text" for field in fields)
        ):
            rejected_count += 1
            results.append(BatchSubmitItemOut(
                document_id=doc.id,
                status="rejected",
                reason="ocr_or_extraction_not_ready",
                review_status=doc.review_status,
            ))
            continue

        summary = review.summarize_validation(db, doc, run)
        if summary.blocking or summary.warnings:
            rejected_count += 1
            results.append(BatchSubmitItemOut(
                document_id=doc.id,
                status="rejected",
                reason="validation_blocking_or_warning",
                review_status=doc.review_status,
            ))
            continue

        # 3. Đủ điều kiện -> chấp nhận và chuyển sang Reviewer
        before = doc.triage_decision
        doc.triage_decision = review.ACCEPT
        doc.triage_by = user.name
        doc.triage_at = _now()
        doc.triage_reason = (body.reason or "").strip() or None

        cid = add_audit(
            db,
            client_id=doc.client_id,
            entity_type="document",
            entity_id=doc.id,
            action="document_triaged",
            actor=user.name,
            data={
                "batch_id": batch.id,
                "engagement_id": batch.engagement_id,
                "before": before,
                "after": review.ACCEPT,
                "via": "batch_submit",
            },
        )
        review.apply_routing(db, doc, actor=user.name, correlation_id=cid)
        log_audit(
            action="document_triaged",
            outcome="success",
            entity_type="document",
            entity_id=doc.id,
            correlation_id=cid,
        )
        accepted_count += 1
        results.append(BatchSubmitItemOut(
            document_id=doc.id,
            status="accepted",
            review_status=doc.review_status,
        ))

    db.commit()
    return BatchSubmitOut(
        batch_id=batch.id,
        accepted_count=accepted_count,
        rejected_count=rejected_count,
        results=results,
    )


@router.post("/documents/{document_id}/reprocess")
def reprocess_document(document_id: str, body: ReprocessIn | None = Body(default=None),
                       db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Chạy lại extraction/classification cho tài liệu needs_review chưa triage; chỉ Engagement Manager."""
    try:
        doc = document_for(db, user, document_id, JOB_RETRY)
    except ApiError as exc:
        target = db.get(Document, document_id)
        if target is not None and exc.code == "forbidden":
            _deny(db, exc, target, "document_reprocess_requested", user)
        raise
    admin = admin_intervention.begin(db, user, doc, JOB_RETRY, body.reason if body else None)

    if doc.triage_decision is not None or doc.review_status in review.LOCKED_REVIEW_STATUSES:
        reject_with_audit(
            db, ApiError("review_not_allowed", document_id=doc.id),
            client_id=doc.client_id, entity_type="document", entity_id=doc.id,
            action="document_reprocess_requested", actor=user.name,
        )

    active = review.jobs.active_job(db, doc.id, "extract")
    created = active is None
    run = review.latest_run(db, doc.id)
    if active is not None:
        job = active
    else:
        if not review.can_reprocess(db, doc):
            reject_with_audit(
                db, ApiError("review_blocked", document_id=doc.id),
                client_id=doc.client_id, entity_type="document", entity_id=doc.id,
                action="document_reprocess_requested", actor=user.name,
            )
        job = review.jobs.enqueue(db, doc, job_type="extract")

    cid = add_audit(
        db, client_id=doc.client_id, entity_type="processing_job", entity_id=job.id,
        action="document_reprocess_requested", actor=user.name,
        correlation_id=job.correlation_id,
        data={"document_id": doc.id, "previous_extraction_run_id": run.id if run else None,
              "reason": "refresh_document_type_classifier", "created": created,
              "attempt_no": job.attempt_no},
    )
    if admin:
        admin.record(db, doc, user=user, action="document_reprocess_requested", correlation_id=cid)
    db.commit()
    log_audit(action="document_reprocess_requested", outcome="success" if created else "duplicate",
              entity_type="processing_job", entity_id=job.id, correlation_id=cid)
    return {"document_id": doc.id, "job_id": job.id, "status": job.status,
            "attempt_no": job.attempt_no, "created": created}


# ---------------------------------------------------------------- tổng hợp và queue

@router.get("/batches/{batch_id}/review-status", response_model=BatchReviewStatusOut)
def batch_review_status(batch_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Số hồ sơ theo queue, trạng thái review, triage và trạng thái pipeline trong lô."""
    batch, perms = batch_for(db, user, batch_id)
    counts = _scoped_counts(db, _batch_scope(user, batch, perms))
    return BatchReviewStatusOut(batch_id=batch.id, client_id=batch.client_id, engagement_id=batch.engagement_id,
                                **counts.model_dump())


@router.get("/clients/{client_id}/engagements/{engagement_id}/review-status",
            response_model=EngagementReviewStatusOut)
def engagement_review_status(client_id: str, engagement_id: str, db: Session = Depends(get_db),
                             user: User = Depends(current_user)):
    perms = engagement_permissions(user, client_id, engagement_id)
    if not perms or (client_id, engagement_id) not in engagement_scopes(db, user):
        raise ApiError("not_found")
    batches = db.scalars(select(Batch).where(Batch.client_id == client_id, Batch.engagement_id == engagement_id)
                         .order_by(Batch.created_at)).all()
    where = [Batch.client_id == client_id, Batch.engagement_id == engagement_id]
    if DOCUMENT_READ not in perms:
        where.append(Submission.actor == user.name)
    total = _scoped_counts(db, where)
    per_batch = [BatchReviewStatusOut(batch_id=b.id, client_id=b.client_id, engagement_id=b.engagement_id,
                                      **_scoped_counts(db, _batch_scope(user, b, perms)).model_dump())
                 for b in batches]
    return EngagementReviewStatusOut(client_id=client_id, engagement_id=engagement_id, batches=per_batch,
                                     **total.model_dump())


def _document_type_column():
    """Loại chứng từ của lần trích xuất mới nhất (cùng thứ tự với review.latest_run)."""
    latest = (select(ExtractionRun.metadata_json["document_type"].as_string())
              .where(ExtractionRun.document_id == Document.id)
              .order_by(ExtractionRun.started_at.desc(), ExtractionRun.id.desc()).limit(1)
              .correlate(Document).scalar_subquery())
    return func.coalesce(latest, "unknown")


def _assignee_column():
    """Reviewer nhận hồ sơ gần nhất. Lần Manager trả về mở case chưa có người nhận nên vẫn giữ người xử lý trước."""
    return (select(ReviewCase.assigned_to)
            .where(ReviewCase.document_id == Document.id, ReviewCase.assigned_to.is_not(None))
            .order_by(ReviewCase.created_at.desc(), ReviewCase.id.desc()).limit(1)
            .correlate(Document).scalar_subquery())


def _queue_scope(db: Session, user: User, queue: str, client_id: str | None, engagement_id: str | None,
                 batch_id: str | None) -> list:
    """Điều kiện chung của queue. Lọc theo khách hàng / lô không được xem -> 404, giống như ID không tồn tại."""
    if client_id and not user.is_admin and client_id not in client_ids_with_access(user):
        raise ApiError("not_found")
    if batch_id:
        batch_for(db, user, batch_id)
    where = [visible_documents_condition(user)]
    if queue == review.NEEDS_RESUBMISSION:
        where.append(Document.review_status == review.NEEDS_RESUBMISSION)
    else:
        where.append(Document.review_queue == queue)
    if client_id:
        where.append(Batch.client_id == client_id)
    if engagement_id:
        where.append(Batch.engagement_id == engagement_id)
    if batch_id:
        where.append(Submission.batch_id == batch_id)
    return where



def _queue_entered_column(queue: str):
    data = AuditLog.after_data
    key = "review_status" if queue == review.NEEDS_RESUBMISSION else "review_queue"
    before = data["before"][key].as_string()
    after = data["after"][key].as_string()
    return (select(func.max(AuditLog.created_at)).where(
        AuditLog.entity_id == Document.id, AuditLog.client_id == Document.client_id,
        AuditLog.entity_type == "document", data["outcome"].as_string() == "success",
        after == queue, before.is_distinct_from(after),
    ).correlate(Document).scalar_subquery())


def _wait_seconds(value, now):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return max(0, int((now - value).total_seconds()))

def _filter_options(db: Session, scope: list) -> QueueFilterOptionsOut:
    """Giá trị đang có trong cùng phạm vi (khách hàng, engagement, lô), chưa áp các bộ lọc còn lại."""
    def values(column) -> list[str]:
        found = db.scalars(select(column).select_from(Document)
                           .join(Submission, Submission.document_id == Document.id)
                           .join(Batch, Batch.id == Submission.batch_id).where(*scope).distinct())
        return sorted(value for value in found if value is not None)

    return QueueFilterOptionsOut(requesters=values(Submission.actor), assignees=values(_assignee_column()),
                                 document_types=values(_document_type_column()),
                                 review_statuses=values(func.coalesce(Document.review_status, "NONE")))


@router.get("/review-queues/{queue}", response_model=QueueListOut)
def list_queue(queue: QueueName, client_id: str | None = None, engagement_id: str | None = None,
               batch_id: str | None = None,
               document_type: str | None = Query(None, max_length=64),
               review_status: ReviewStatusFilter | None = None,
               requester: str | None = Query(None, max_length=128, description="Người gửi hồ sơ"),
               assignee: str | None = Query(None, max_length=128, description="Reviewer xử lý gần nhất"),
               unassigned: bool = Query(False, description="Chỉ hồ sơ chưa Reviewer nào nhận"),
               q: str | None = Query(None, max_length=255, description="Tên file, mã chứng từ hoặc người gửi"),
               min_wait_hours: int | None = Query(None, ge=1, le=8760),
               include_options: bool = Query(False, description="Trả kèm các giá trị để dựng bộ lọc"),
               limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
               db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Danh sách hồ sơ trong một queue, chỉ trong phạm vi người dùng được xem.

    Mọi bộ lọc chạy trong truy vấn, trước khi đếm `total` và phân trang. Thứ tự cố định theo ngày nhận, mã hồ sơ
    và mã lô nên các trang không lặp hay sót hồ sơ.
    NEEDS_RESUBMISSION là danh sách trả về Requester (theo `review_status`), không phải queue của Reviewer.
    """
    where = _queue_scope(db, user, queue, client_id, engagement_id, batch_id)
    options = _filter_options(db, where) if include_options else None
    type_col, assignee_col = _document_type_column(), _assignee_column()
    now = _now()
    entered_col = _queue_entered_column(queue)
    if min_wait_hours is not None:
        where.append(entered_col <= now - timedelta(hours=min_wait_hours))
    if document_type:
        where.append(type_col == document_type)
    if review_status:
        where.append(Document.review_status.is_(None) if review_status == "NONE"
                     else Document.review_status == review_status)
    if requester:
        where.append(Submission.actor == requester)
    if unassigned:
        where.append(assignee_col.is_(None))
    elif assignee:
        where.append(assignee_col == assignee)
    if q and q.strip():
        term = q.strip()
        where.append(or_(Document.original_name.icontains(term, autoescape=True), Document.id == term,
                         Submission.actor.icontains(term, autoescape=True)))
    rows_q = (select(Document, Submission.batch_id, Batch.client_id, Batch.engagement_id,
                     type_col.label("document_type"), assignee_col.label("assigned_to"), entered_col.label("queue_entered_at"))
              .join(Submission, Submission.document_id == Document.id).join(Batch, Batch.id == Submission.batch_id)
              .where(*where).distinct())
    total = db.scalar(select(func.count()).select_from(rows_q.subquery())) or 0
    rows = db.execute(rows_q.order_by(Document.received_at, Document.id, Submission.batch_id)
                      .limit(limit).offset(offset)).all()
    senders: dict[tuple[str, str], set[str]] = {}
    if rows:
        for doc_id, b_id, actor in db.execute(
                select(Submission.document_id, Submission.batch_id, Submission.actor)
                .join(Batch, Batch.id == Submission.batch_id)
                .where(visible_documents_condition(user), Submission.document_id.in_({row[0].id for row in rows}))):
            senders.setdefault((doc_id, b_id), set()).add(actor)
    return QueueListOut(queue=queue, total=total, filter_options=options, items=[QueueItemOut(
        **_state(doc), batch_id=b_id, client_id=c_id, engagement_id=e_id, file_name=doc.original_name,
        mime_type=doc.mime_type, uploaded_by=doc.uploaded_by, submitted_by=sorted(senders.get((doc.id, b_id), ())),
        assigned_to=assigned_to, document_type=doc_type, received_at=_iso(doc.received_at),
        queue_entered_at=_iso(entered_at), queue_wait_seconds=_wait_seconds(entered_at, now))
        for doc, b_id, c_id, e_id, doc_type, assigned_to, entered_at in rows])


# ---------------------------------------------------------------- màn hình Reviewer

@router.get("/documents/{document_id}/review", response_model=ReviewDetailOut)
def get_review(document_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Kết quả trích xuất (gốc, đã sửa), độ tin cậy, validation hiện tại và lịch sử sửa của hồ sơ."""
    doc = document_for(db, user, document_id)
    return review_detail(db, doc, user)


@router.patch("/documents/{document_id}/fields/{field_id}", response_model=ReviewDetailOut)
def correct_field(document_id: str, field_id: str, body: FieldCorrectionIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Lưu nháp một lần sửa: giữ giá trị trích xuất gốc, ghi lịch sử, chạy lại kiểm tra G4T-29/G4T-30."""
    doc = document_for(db, user, document_id)
    review_integrity.lock_document(db, doc)
    run = review.latest_run(db, doc.id)
    field = db.get(ExtractedField, field_id, populate_existing=True)
    if run is None or field is None or field.extraction_run_id != run.id:
        raise ApiError("not_found")
    try:
        document_for(db, user, document_id, DOCUMENT_REVIEW)
        admin = admin_intervention.begin(db, user, doc, DOCUMENT_REVIEW, body.reason)
        _require_reviewable(doc)
        _require_requester_decision(doc)
    except ApiError as exc:
        _deny(db, exc, doc, "field_corrected", user)
    value = None
    if body.value is not None:
        try:
            value = normalize_correction(field.field_name, body.value, document_type=(run.metadata_json or {}).get("document_type"))
        except InvalidValue as bad:
            reject_with_audit(db, ApiError("invalid_field_value", document_id=doc.id,
                                           details={"field_name": bad.field_name, "expected": bad.expected}),
                              client_id=doc.client_id, entity_type="document", entity_id=doc.id,
                              action="field_corrected", actor=user.name, data={"extracted_field_id": field.id,
                                                                                "field_name": field.field_name})
    case = _open_case(db, doc, user)
    change = ReviewChange(review_case_id=case.id, extracted_field_id=field.id, field_name=field.field_name,
                          old_value=review.effective_value(field), new_value=value if value is not None else
                          field.normalized_value, reason=body.reason.strip(), actor=user.name)
    db.add(change)
    field.corrected_value = value
    field.corrected_by, field.corrected_at = (user.name, _now()) if value is not None else (None, None)
    field.correction_reason = body.reason.strip() if value is not None else None
    db.flush()
    revision = review.revalidate(db, doc, run)
    summary = review.summarize_validation(db, doc, run)
    target_queue = (review.NEEDS_CORRECTION
                    if summary.blocking or summary.warnings or summary.document_verdict not in ("passed", "not_checked")
                    else doc.review_queue)
    cid = add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id, action="field_corrected",
                    actor=user.name, data={"extracted_field_id": field.id, "field_name": field.field_name,
                                           "review_change_id": change.id, "validation_revision": revision})
    if admin:
        admin.record(db, doc, user=user, action="field_corrected", correlation_id=cid)
    review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=target_queue,
                            status=review.IN_REVIEW, reason="draft_saved", correlation_id=cid)
    db.commit()
    log_audit(action="field_corrected", outcome="success", entity_type="document", entity_id=doc.id,
              correlation_id=cid)
    return review_detail(db, doc, user)


@router.post("/documents/{document_id}/ready-for-review", response_model=ReviewDetailOut)
def mark_ready_for_review(document_id: str, body: ReadyForReviewIn, db: Session = Depends(get_db),
                          user: User = Depends(current_user)):
    """Reviewer xác nhận tường minh hồ sơ đã đối chiếu và đưa vào Ready for review."""
    doc = document_for(db, user, document_id)
    review_integrity.lock_document(db, doc)
    try:
        document_for(db, user, document_id, DOCUMENT_REVIEW)
        admin = admin_intervention.begin(db, user, doc, DOCUMENT_REVIEW, body.reason)
        _require_reviewable(doc)
        _require_requester_decision(doc)
        run = review.latest_run(db, doc.id)
        job = review.latest_job(db, doc.id)
        fields = review.run_fields(db, run) if run is not None else []
        if (job is None or job.status != review.jobs.JobStatus.SUCCEEDED or run is None
                or (run.status != "succeeded" and not (
                    run.status == "needs_review"
                    and doc.triage_decision == review.INVALID
                ))
                or not any(field.field_name != "page_text" for field in fields)):
            raise ApiError("review_blocked", document_id=doc.id)
        summary = review.summarize_validation(db, doc, run) if run is not None else None
        if summary is None or summary.blocking or summary.warnings:
            raise ApiError("review_blocked", document_id=doc.id)
        if summary.document_verdict not in ("passed", "not_checked"):
            raise ApiError("review_blocked", document_id=doc.id)
    except ApiError as exc:
        _deny(db, exc, doc, "review_marked_ready", user)
    cid = add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id,
                    action="review_marked_ready", actor=user.name,
                    data={"reason": body.reason.strip(), "document_verdict": summary.document_verdict})
    if admin:
        admin.record(db, doc, user=user, action="review_marked_ready", correlation_id=cid)
    review.set_review_state(db, doc, actor=user.name, action="review_status_changed",
                            queue=review.READY_FOR_REVIEW, status=review.IN_REVIEW,
                            reason="reviewer_confirmed_ready", correlation_id=cid)
    db.commit()
    log_audit(action="review_marked_ready", outcome="success", entity_type="document",
              entity_id=doc.id, correlation_id=cid)
    return review_detail(db, doc, user)


@router.post("/documents/{document_id}/submit-review", response_model=ReviewDetailOut)
def submit_review(document_id: str, body: SubmitReviewIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Gửi kết quả review. Gửi Manager chỉ khi không còn kiểm tra chặn và hồ sơ không ở PROCESSING_ERROR.

    Lúc gửi Manager, phiên bản dữ liệu (mã băm) được ghi lại; Manager chỉ duyệt được đúng phiên bản đó.
    """
    doc = document_for(db, user, document_id)
    review_integrity.lock_document(db, doc)
    run = review.latest_run(db, doc.id)
    try:
        document_for(db, user, document_id, DOCUMENT_REVIEW)
        admin = admin_intervention.begin(db, user, doc, DOCUMENT_REVIEW, body.note)
        _require_reviewable(doc)
        if body.outcome in (review.WAITING_MANAGER_APPROVAL, review.NEEDS_RESUBMISSION):
            _require_requester_decision(doc)
        if body.outcome == review.WAITING_MANAGER_APPROVAL:
            summary = review.summarize_validation(db, doc, run) if run is not None else None
            if (
                summary is None
                or summary.blocking
                or summary.warnings
                or summary.document_verdict not in ("passed", "not_checked")
                or doc.review_queue != review.READY_FOR_REVIEW
                or review.latest_job(db, doc.id) is None
                or review.latest_job(db, doc.id).status != review.jobs.JobStatus.SUCCEEDED
                or run is None
                or not (
                    run.status == "succeeded"
                    or (
                        run.status == "needs_review"
                        and doc.triage_decision == review.INVALID
                    )
                )
                or not any(
                    field.field_name != "page_text"
                    for field in review.run_fields(db, run)
                )
            ):
                raise ApiError("review_blocked", document_id=doc.id)
    except ApiError as exc:
        _deny(db, exc, doc, "review_submitted", user)

    queue = {review.WAITING_MANAGER_APPROVAL: None, review.NEEDS_RESUBMISSION: None,
             review.PROCESSING_RETRY: review.PROCESSING_ERROR}.get(body.outcome, doc.review_queue)
    case = _open_case(db, doc, user)
    case.status, case.closed_at = body.outcome.lower(), _now()
    version = (review_integrity.record_submitted_version(db, doc, case, run, user.name)
               if body.outcome == review.WAITING_MANAGER_APPROVAL else None)
    cid = add_audit(db, client_id=doc.client_id, entity_type="document", entity_id=doc.id, action="review_submitted",
                    actor=user.name, data={"outcome": body.outcome, "review_case_id": case.id,
                                           "data_version": version,
                                           "has_note": bool((body.note or "").strip())})
    if admin:
        admin.record(db, doc, user=user, action="review_submitted", correlation_id=cid)
    if body.note and body.note.strip():
        db.add(ReviewChange(review_case_id=case.id, extracted_field_id=None, field_name="__review_note__",
                            old_value=None, new_value=None, reason=body.note.strip(), actor=user.name))
    review.set_review_state(db, doc, actor=user.name, action="review_status_changed", queue=queue,
                            status=body.outcome, reason=f"review_{body.outcome.lower()}", correlation_id=cid)
    db.commit()
    log_audit(action="review_submitted", outcome="success", entity_type="document", entity_id=doc.id,
              correlation_id=cid)
    return review_detail(db, doc, user)
    