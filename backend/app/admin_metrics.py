"""Read-only internal metrics for G4T-115. No public API or schema changes.

Counts represent unique documents in mutually exclusive current workflow stages.
Failure rates describe recorded terminal attempts, not individual OCR providers.
No document text, filenames, customer identities, notes or raw audit data leave
these helpers. Missing evidence is represented by None, never invented ages.
"""
from collections import defaultdict
from datetime import datetime, timezone

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from . import jobs, review
from .domain_models import AuditLog, ExtractedField, ExtractionRun
from .models import Document, ProcessingJob
from .states import State


_STAGE_ROLES = {
    "worker_queued": "worker",
    "worker_running": "worker",
    "processing_error": "worker",
    "requester_triage": "requester",
    "requester_resubmission": "requester",
    "reviewer": "reviewer",
    "em_approval": "engagement_manager",
}
_TERMINAL_DOCUMENTS = (State.APPROVED, State.REJECTED, State.SUPERSEDED, State.QUARANTINED)


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _review_stage(queue, status):
    if status in (review.APPROVED, review.SUPERSEDED):
        return None
    if status == review.WAITING_MANAGER_APPROVAL:
        return "em_approval"
    if status == review.NEEDS_RESUBMISSION:
        return "requester_resubmission"
    if queue == review.PROCESSING_ERROR:
        return "processing_error"
    if queue in (review.READY_FOR_REVIEW, review.NEEDS_CORRECTION):
        return "reviewer"
    return None


def _latest_job():
    return select(
        ProcessingJob.document_id, ProcessingJob.client_id,
        ProcessingJob.status, ProcessingJob.created_at,
        ProcessingJob.started_at, ProcessingJob.finished_at,
        func.row_number().over(
            partition_by=(ProcessingJob.client_id, ProcessingJob.document_id),
            order_by=(ProcessingJob.attempt_no.desc(), ProcessingJob.created_at.desc(), ProcessingJob.id.desc()),
        ).label("rn"),
    ).where(ProcessingJob.job_type == "extract").subquery()


def _latest_run():
    return select(
        ExtractionRun.id, ExtractionRun.document_id, ExtractionRun.client_id, ExtractionRun.status,
        func.row_number().over(
            partition_by=(ExtractionRun.client_id, ExtractionRun.document_id),
            order_by=(ExtractionRun.started_at.desc(), ExtractionRun.id.desc()),
        ).label("rn"),
    ).subquery()


def _later(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return max(_utc(a), _utc(b))


def _current_queue_entries(db: Session) -> dict:
    """Internal identities and stage entry times; never serialize this map."""
    j, r = _latest_job(), _latest_run()
    structured = select(ExtractedField.id).where(
        ExtractedField.extraction_run_id == r.c.id, ExtractedField.field_name != "page_text"
    ).correlate(r).exists()
    rows = db.execute(select(
        Document.id, Document.client_id, Document.status, Document.triage_decision,
        Document.review_queue, Document.review_status,
        j.c.status.label("job_status"), j.c.created_at, j.c.started_at, j.c.finished_at,
        r.c.status.label("run_status"), structured.label("structured"),
    ).outerjoin(j, and_(j.c.document_id == Document.id, j.c.client_id == Document.client_id, j.c.rn == 1))
      .outerjoin(r, and_(r.c.document_id == Document.id, r.c.client_id == Document.client_id, r.c.rn == 1))
      .where(Document.status.not_in(_TERMINAL_DOCUMENTS)))
    current = {}
    for row in rows:
        if row.review_status in (review.APPROVED, review.SUPERSEDED):
            continue
        stage, entered = _review_stage(row.review_queue, row.review_status), None
        if stage not in ("em_approval", "requester_resubmission"):
            if row.job_status == jobs.JobStatus.QUEUED:
                stage, entered = "worker_queued", row.created_at
            elif row.job_status == jobs.JobStatus.RUNNING:
                stage, entered = "worker_running", row.started_at
            elif stage == "processing_error":
                # A dead-letter is a distinct technical stage, never a business queue.
                entered = row.finished_at if row.job_status == jobs.JobStatus.DEAD_LETTER else None
            elif row.job_status == jobs.JobStatus.DEAD_LETTER:
                stage, entered = "processing_error", row.finished_at
            elif (stage is None and row.status == State.NEEDS_REVIEW
                  and row.triage_decision is None and row.review_queue is None
                  and row.job_status == jobs.JobStatus.SUCCEEDED
                  and row.run_status in ("succeeded", "needs_review") and row.structured):
                stage, entered = "requester_triage", row.finished_at
        if stage is not None:
            current[(row.client_id, row.id)] = [stage, entered]

    # Select only known workflow fields from audit JSON; never read note or payload.
    data = AuditLog.after_data
    events = db.execute(select(
        AuditLog.client_id, AuditLog.entity_id, AuditLog.action, AuditLog.created_at,
        data["before"]["review_queue"].as_string().label("before_queue"),
        data["before"]["review_status"].as_string().label("before_status"),
        data["after"]["review_queue"].as_string().label("after_queue"),
        data["after"]["review_status"].as_string().label("after_status"),
    ).join(Document, and_(Document.id == AuditLog.entity_id, Document.client_id == AuditLog.client_id))
      .where(Document.status.not_in(_TERMINAL_DOCUMENTS), AuditLog.entity_type == "document",
             AuditLog.action.in_(("review_status_changed", "review_queue_changed", "document_triage_restored")),
             data["outcome"].as_string() == "success"))
    for event in events:
        item = current.get((event.client_id, event.entity_id))
        if item is None:
            continue
        stage, entered = item
        if event.action == "document_triage_restored":
            if stage == "requester_triage" and entered is not None:
                item[1] = _later(entered, event.created_at)
            continue
        before = _review_stage(event.before_queue, event.before_status)
        after = _review_stage(event.after_queue, event.after_status)
        if before != after and after == stage and stage in (
            "reviewer", "em_approval", "requester_resubmission", "processing_error"
        ):
            item[1] = _later(entered, event.created_at)

    return current


def queue_age_metrics(db: Session, *, now: datetime | None = None,
                      overdue_after_seconds: int | None = None) -> list[dict]:
    """Current stage counts and age coverage. An SLA is opt-in, not a made-up policy.

    Reviewer age starts at entrance into the Reviewer stage (including EM return),
    not on every draft save or movement between its two business queues. A missing
    workflow transition timestamp remains unknown. For requester triage the clock
    starts at a finished extraction attempt or a later recorded triage restore.
    """
    now = _utc(now or datetime.now(timezone.utc))
    if overdue_after_seconds is not None and overdue_after_seconds <= 0:
        raise ValueError("overdue_after_seconds must be positive")
    current = _current_queue_entries(db)
    ages = defaultdict(list)
    counts = defaultdict(int)
    for stage, entered in current.values():
        counts[stage] += 1
        if entered is not None and _utc(entered) <= now:
            ages[stage].append(int((now - _utc(entered)).total_seconds()))
    result = []
    for stage, role in _STAGE_ROLES.items():
        known = ages[stage]
        result.append({
            "stage": stage, "role": role, "count": counts[stage],
            "known_age_count": len(known), "unknown_age_count": counts[stage] - len(known),
            "oldest_age_seconds": max(known, default=None),
            "average_age_seconds": round(sum(known) / len(known), 1) if known else None,
            "overdue_after_seconds": overdue_after_seconds,
            "known_overdue_count": (
                sum(age >= overdue_after_seconds for age in known)
                if overdue_after_seconds is not None else None
            ),
        })
    return result


# Explicit server-owned error-code groups. These are reasons, not measured
# per-provider executions: unknown/ambiguous codes must not become fake OCR data.
_ERROR_GROUPS = {
    "ocr_timeout": "ocr", "ocr_unavailable": "ocr",
    "ownership_mismatch": "validation", "xml_schema_invalid": "validation",
    "unsafe_input": "input_security", "xml_unsafe": "input_security",
    "original_missing": "storage", "original_tampered": "storage",
    "original_storage_unavailable": "storage", "lease_expired": "worker",
    "parser_error": "extraction", "unsupported_document": "extraction",
    "xml_malformed": "extraction", "xml_unsupported_variant": "extraction",
    "pdf_unreadable": "extraction", "pdf_encrypted": "extraction",
    "corrupted_image": "extraction", "image_too_large": "extraction",
}


def processing_error_metrics(db: Session) -> dict:
    """All recorded extract attempts; terminal-only denominator, safe codes only."""
    job = ProcessingJob
    status_rows = db.execute(select(job.status, func.count()).where(job.job_type == "extract").group_by(job.status))
    counts = {status: count for status, count in status_rows}
    failed = counts.get(jobs.JobStatus.FAILED, 0) + counts.get(jobs.JobStatus.DEAD_LETTER, 0)
    completed = failed + counts.get(jobs.JobStatus.SUCCEEDED, 0)
    retry_count = db.scalar(select(func.count()).select_from(job).where(
        job.job_type == "extract", job.retry_of_job_id.is_not(None))) or 0
    grouped = {}
    for code, count, last_error in db.execute(select(
        job.error_code, func.count(), func.max(job.finished_at),
    ).where(job.job_type == "extract", job.status.in_((jobs.JobStatus.FAILED, jobs.JobStatus.DEAD_LETTER)))
      .group_by(job.error_code)):
        code = code if code in jobs.SAFE_ERRORS else "unknown"
        item = grouped.setdefault(code, {"error_code": code, "group": _ERROR_GROUPS.get(code, "unknown"),
                                        "count": 0, "last_error_at": None})
        item["count"] += count
        item["last_error_at"] = _later(item["last_error_at"], last_error)
    for item in grouped.values():
        timestamp = item["last_error_at"]
        item["last_error_at"] = _utc(timestamp).isoformat() if timestamp is not None else None
    return {"scope": "all_recorded_extract_attempts", "terminal_attempts": completed,
            "failed_attempts": failed, "retry_attempts": retry_count,
            "failure_rate_percent": round(100 * failed / completed, 2) if completed else None,
            "by_error_code": sorted(grouped.values(), key=lambda row: (-row["count"], row["error_code"]))}
