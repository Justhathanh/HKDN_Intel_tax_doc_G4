"""Workflow review phía server (G4T-98): triage, định tuyến 3 queue, sửa trường, kiểm tra lại.

Nguyên tắc (chốt trong "Kế hoạch Sprint 4 THTAX", 15/12):

- `documents.status` là trạng thái pipeline (G4T-5, Thuận). Workflow review dùng cột riêng:
  `triage_decision`, `review_queue`, `review_status`.
- G4T-98 KHÔNG cài lại quy tắc validation: chỉ đọc kết quả của G4T-29 (`field_validations`) và G4T-30
  (`document_validations`). Sau khi Reviewer sửa trường thì gọi lại đúng các hàm của G4T-29/G4T-30.
- Queue là truy vấn trên DB (không dùng RabbitMQ/Kafka). Định tuyến:
    1. Job trích xuất cuối cùng vào dead_letter, hoặc lần trích xuất thất bại -> PROCESSING_ERROR.
    2. Có kiểm tra chặn (failed), cảnh báo (warning), trường needs_review/conflict, chứng từ chưa được kiểm tra
       mức tài liệu (PDF/ảnh ở Sprint 4) hoặc không có trường nào để kiểm tra -> NEEDS_CORRECTION.
    3. Không còn gì ở trên -> READY_FOR_REVIEW.
    4. Triage DUPLICATE / IRRELEVANT: không vào Reviewer queue. INVALID: NEEDS_CORRECTION. NEEDS_RESUBMISSION: trả về Requester.
- Chưa có quyết định triage được coi như ACCEPT (file đã qua kiểm tra an toàn lúc upload).
- Mọi lần đổi queue / trạng thái review đều ghi audit (G4T-95).
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import jobs
from .audit import add_audit
from .document_validation import document_findings, document_verdict
from .domain_models import DocumentValidation, ExtractedField, ExtractionRun, FieldValidation
from .field_validation import validate_fields
from .models import Document, ProcessingJob
from .xml_parser import PARSER_NAME as XML_PARSER_NAME

# Quyết định tiếp nhận (Requester)
ACCEPT = "ACCEPT"
DUPLICATE = "DUPLICATE"
INVALID = "INVALID"
IRRELEVANT = "IRRELEVANT"
NEEDS_RESUBMISSION = "NEEDS_RESUBMISSION"
TRIAGE_DECISIONS = (ACCEPT, DUPLICATE, INVALID, IRRELEVANT, NEEDS_RESUBMISSION)

# Ba queue của Reviewer
READY_FOR_REVIEW = "READY_FOR_REVIEW"
NEEDS_CORRECTION = "NEEDS_CORRECTION"
PROCESSING_ERROR = "PROCESSING_ERROR"
QUEUES = (READY_FOR_REVIEW, NEEDS_CORRECTION, PROCESSING_ERROR)

# Trạng thái review. REVIEWED và WAITING_MANAGER_APPROVAL là cùng một giá trị; EXPORTABLE = APPROVED.
IN_REVIEW = "IN_REVIEW"
WAITING_MANAGER_APPROVAL = "WAITING_MANAGER_APPROVAL"
PROCESSING_RETRY = "PROCESSING_RETRY"
MANUAL_INVESTIGATION = "MANUAL_INVESTIGATION"
APPROVED = "APPROVED"
RETURNED = "RETURNED"
REVIEW_STATUSES = (IN_REVIEW, WAITING_MANAGER_APPROVAL, NEEDS_RESUBMISSION, PROCESSING_RETRY,
                   MANUAL_INVESTIGATION, APPROVED, RETURNED)
SUBMIT_OUTCOMES = (WAITING_MANAGER_APPROVAL, NEEDS_RESUBMISSION, PROCESSING_RETRY, MANUAL_INVESTIGATION)

# Đã qua Reviewer: kết quả xử lý lại không tự đổi queue nữa, phải đi qua Manager (G4T-33) trả về.
LOCKED_REVIEW_STATUSES = frozenset({WAITING_MANAGER_APPROVAL, APPROVED})
NO_QUEUE_TRIAGE = frozenset({DUPLICATE, IRRELEVANT, NEEDS_RESUBMISSION})

# field_status sau khi Reviewer sửa: giá trị đã được người xác nhận
CORRECTED_STATUS = "present"


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- đọc kết quả G4T-29 / G4T-30

def latest_run(db: Session, document_id: str) -> ExtractionRun | None:
    return db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == document_id)
                     .order_by(ExtractionRun.started_at.desc(), ExtractionRun.id.desc()).limit(1))


def latest_job(db: Session, document_id: str) -> ProcessingJob | None:
    return db.scalar(select(ProcessingJob).where(ProcessingJob.document_id == document_id,
                                                 ProcessingJob.job_type == "extract")
                     .order_by(ProcessingJob.attempt_no.desc(), ProcessingJob.created_at.desc()).limit(1))


def run_fields(db: Session, run: ExtractionRun) -> list[ExtractedField]:
    return list(db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id)
                           .order_by(ExtractedField.created_at, ExtractedField.id)))


def effective_value(field: ExtractedField) -> str | None:
    return field.corrected_value if field.corrected_value is not None else field.normalized_value


def effective_view(field: ExtractedField) -> SimpleNamespace:
    """Trường như sau khi Reviewer sửa, đúng dạng mà G4T-29/G4T-30 đọc. Không đổi bản ghi gốc."""
    if field.corrected_value is None:
        return SimpleNamespace(field_name=field.field_name, raw_value=field.raw_value,
                               normalized_value=field.normalized_value, field_status=field.field_status,
                               extraction_method=field.extraction_method)
    return SimpleNamespace(field_name=field.field_name, raw_value=field.corrected_value,
                           normalized_value=field.corrected_value, field_status=CORRECTED_STATUS,
                           extraction_method="manual")


def current_field_validations(db: Session, run: ExtractionRun) -> list[FieldValidation]:
    """Kết quả G4T-29 của lần kiểm tra mới nhất (revision lớn nhất) trên lần trích xuất này."""
    base = (select(FieldValidation).join(ExtractedField, ExtractedField.id == FieldValidation.extracted_field_id)
            .where(ExtractedField.extraction_run_id == run.id))
    revision = db.scalar(select(func.max(FieldValidation.revision))
                         .join(ExtractedField, ExtractedField.id == FieldValidation.extracted_field_id)
                         .where(ExtractedField.extraction_run_id == run.id))
    if revision is None:
        return []
    return list(db.scalars(base.where(FieldValidation.revision == revision)
                           .order_by(FieldValidation.created_at, FieldValidation.id)))


def current_document_validations(db: Session, document_id: str, run: ExtractionRun) -> list[DocumentValidation]:
    """Kết quả G4T-30 của lần kiểm tra mới nhất gắn với lần trích xuất này (details.extraction_run_id)."""
    rows = [row for row in db.scalars(select(DocumentValidation).where(DocumentValidation.document_id == document_id)
                                      .order_by(DocumentValidation.created_at, DocumentValidation.id))
            if (row.details or {}).get("extraction_run_id") == run.id]
    if not rows:
        return []
    revision = max(row.revision for row in rows)
    return [row for row in rows if row.revision == revision]


def _finding(row: DocumentValidation) -> dict:
    return {"rule_code": row.rule_code, "status": row.status, "details": row.details or {}}


@dataclass(frozen=True)
class ValidationSummary:
    blocking: list[str]   # mã quy tắc chặn đang không đạt
    warnings: list[str]   # cảnh báo / trường cần người xem
    document_verdict: str  # passed | failed | not_checked

    @property
    def clean(self) -> bool:
        return not self.blocking and not self.warnings and self.document_verdict == "passed"


def summarize_validation(db: Session, document: Document, run: ExtractionRun) -> ValidationSummary:
    fields = run_fields(db, run)
    blocking: list[str] = []
    warnings: list[str] = []
    for row in current_field_validations(db, run):
        if row.status == "failed":
            blocking.append(row.rule_code)
        elif row.status == "warning":
            warnings.append(row.rule_code)
    for field in fields:
        if field.corrected_value is None and field.field_status in ("needs_review", "conflict"):
            warnings.append(f"field_{field.field_status}")
    doc_rows = current_document_validations(db, document.id, run)
    verdict = document_verdict([_finding(r) for r in doc_rows])
    for row in doc_rows:
        if row.status == "failed" and (row.details or {}).get("blocking", True):
            blocking.append(row.rule_code)
    return ValidationSummary(blocking=sorted(set(blocking)), warnings=sorted(set(warnings)),
                             document_verdict=verdict)


# ---------------------------------------------------------------- định tuyến queue

def compute_queue(db: Session, document: Document) -> tuple[str | None, str]:
    """Queue đúng theo dữ liệu hiện tại và lý do ngắn (ghi vào audit, không chứa dữ liệu chứng từ)."""
    if document.triage_decision in NO_QUEUE_TRIAGE:
        return None, f"triage_{document.triage_decision.lower()}"
    if document.triage_decision == INVALID:
        return NEEDS_CORRECTION, "requester_flagged_extraction"
    job = latest_job(db, document.id)
    if job is not None and job.status == jobs.JobStatus.DEAD_LETTER:
        return PROCESSING_ERROR, "job_dead_letter"
    if job is None or job.status != jobs.JobStatus.SUCCEEDED:
        return None, "processing_not_finished"
    run = latest_run(db, document.id)
    if run is None or run.status == "failed":
        return PROCESSING_ERROR, "extraction_failed"
    if run.status != "succeeded":  # ví dụ PDF chưa OCR (needs_ocr): cần người nhập / kiểm tra
        return NEEDS_CORRECTION, f"extraction_{run.status}"
    fields = run_fields(db, run)
    if not any(field.field_name != "page_text" for field in fields):
        return NEEDS_CORRECTION, "structured_fields_missing"
    summary = summarize_validation(db, document, run)
    if summary.blocking:
        return NEEDS_CORRECTION, "validation_blocking"
    if summary.warnings:
        return NEEDS_CORRECTION, "validation_warning"
    if summary.document_verdict == "not_checked":
        # Sprint 4 G4T-30 intentionally defers whole-document checks for PDF/images.
        # "not_checked" is informational, not a failed validation: when extraction and
        # all available field/conflict checks are clean, the invoice is ready for Reviewer
        # to compare with the original. Never apply this exception to XML or failed rules.
        deferred_check = any(
            row.rule_code == "whole_document_checks" and row.status == "not_checked"
            for row in current_document_validations(db, document.id, run)
        )
        supported_unchecked_mime = (
            document.mime_type == "application/pdf" or document.mime_type.startswith("image/")
        )
        if deferred_check and supported_unchecked_mime:
            return READY_FOR_REVIEW, "field_validation_passed_document_checks_deferred"
        return NEEDS_CORRECTION, "document_validation_not_checked"
    if summary.document_verdict != "passed":
        return NEEDS_CORRECTION, f"document_validation_{summary.document_verdict}"
    return READY_FOR_REVIEW, "validation_passed"


def set_review_state(db: Session, document: Document, *, actor: str, action: str,
                     queue: str | None, status: str | None, reason: str,
                     correlation_id: str | None = None, data: dict | None = None) -> str | None:
    """Đổi queue / trạng thái review và ghi audit nếu có thay đổi. Trả correlation_id (None nếu không đổi)."""
    before = {"review_queue": document.review_queue, "review_status": document.review_status}
    if before == {"review_queue": queue, "review_status": status}:
        return None
    document.review_queue, document.review_status = queue, status
    return add_audit(db, client_id=document.client_id, entity_type="document", entity_id=document.id,
                     action=action, actor=actor, correlation_id=correlation_id,
                     data={**(data or {}), "reason": reason, "before": before,
                           "after": {"review_queue": queue, "review_status": status}})


def apply_routing(db: Session, document: Document, *, actor: str, correlation_id: str | None = None,
                  force: bool = False) -> str | None:
    """Tính lại queue và lưu. Hồ sơ đã gửi Manager / đã duyệt chỉ đổi khi `force` (Manager trả về)."""
    if document.review_status in LOCKED_REVIEW_STATUSES and not force:
        return None
    queue, reason = compute_queue(db, document)
    status = document.review_status
    if document.triage_decision == NEEDS_RESUBMISSION:
        status = NEEDS_RESUBMISSION
    elif document.triage_decision in NO_QUEUE_TRIAGE:
        status = None
    elif status in (PROCESSING_RETRY, NEEDS_RESUBMISSION) and queue is not None:
        status = None  # đã xử lý lại / đã tiếp nhận lại: quay về luồng review bình thường
    return set_review_state(db, document, actor=actor, action="review_queue_changed", queue=queue,
                            status=status, reason=reason, correlation_id=correlation_id)


def route_after_job(session_factory, job_id: str, actor: str = "worker") -> None:
    """Worker gọi sau khi job kết thúc (transaction riêng): cập nhật queue của tài liệu."""
    with session_factory() as db:
        job = db.get(ProcessingJob, job_id)
        if job is None or not jobs.is_terminal(job.status):
            return
        if job.status == jobs.JobStatus.FAILED:
            return  # còn lần thử tự động: chưa kết luận
        document = db.get(Document, job.document_id)
        if document is None:
            return
        apply_routing(db, document, actor=actor, correlation_id=job.correlation_id)
        db.commit()


# ---------------------------------------------------------------- kiểm tra lại sau khi sửa (gọi G4T-29/30)

def revalidate(db: Session, document: Document, run: ExtractionRun) -> int:
    """Chạy lại quy tắc G4T-29 (mọi nguồn) và G4T-30 (chỉ XML) trên giá trị sau khi sửa; ghi revision mới."""
    fields = run_fields(db, run)
    old_field_rev = db.scalar(select(func.max(FieldValidation.revision))
                              .join(ExtractedField, ExtractedField.id == FieldValidation.extracted_field_id)
                              .where(ExtractedField.extraction_run_id == run.id))
    old_doc_rev = max((r.revision for r in current_document_validations(db, document.id, run)), default=None)
    revision = max(old_field_rev or 0, old_doc_rev or 0) + 1

    by_name = {f.field_name: f for f in fields}
    for check in validate_fields([effective_view(f) for f in fields]):
        field = by_name.get(check.field_name)
        if field is None:
            continue
        db.add(FieldValidation(extracted_field_id=field.id, rule_code=check.rule_code, status=check.status,
                               message=check.message, expected_value=check.expected_value,
                               actual_value=check.actual_value, revision=revision))

    old_doc_rows = current_document_validations(db, document.id, run)
    if run.extractor_name == XML_PARSER_NAME:
        findings = document_findings(_parse_view(fields))
    else:  # PDF / ảnh: G4T-30 Sprint 4 chưa kiểm tra mức tài liệu, giữ kết luận not_checked
        findings = [_finding(r) for r in old_doc_rows]
    for finding in findings:
        details = {k: v for k, v in finding["details"].items() if k not in ("extraction_run_id", "job_id")}
        db.add(DocumentValidation(document_id=document.id, validation_scope="whole_document",
                                  rule_code=finding["rule_code"], status=finding["status"], revision=revision,
                                  details={**details, "extraction_run_id": run.id, "job_id": run.job_id,
                                           "revalidated_after_correction": True}))
    db.flush()
    return revision


def _parse_view(fields: Iterable[ExtractedField]) -> SimpleNamespace:
    """Dạng tối thiểu của XmlParseResult mà `document_findings` (G4T-30) đọc, dựng từ giá trị sau khi sửa."""
    views = [effective_view(f) for f in fields]
    return SimpleNamespace(
        fields=views,
        schema_check=SimpleNamespace(
            missing_required=sorted(v.field_name for v in views if v.field_status == "missing"),
            conflicts=sorted(v.field_name for v in views if v.field_status == "conflict")))
