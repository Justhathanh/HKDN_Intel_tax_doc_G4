"""Read-only evidence-based metrics for Admin Operations (G4T-115).

Internal service only. Do not return row identities, raw audit payloads, OCR
text, field values, names, original evidence or customer data from these methods.
"""
import json
from datetime import datetime, timezone

from sqlalchemy import and_, func, literal, select, union_all
from sqlalchemy.orm import Session

from . import review
from .admin_metrics import _current_queue_entries, _latest_run, _utc, _later
from .domain_models import AuditLog, DocumentValidation, ExtractedField, ExtractionRun, FieldValidation
from .errors import ERRORS
from .models import Document, ProcessingJob, Submission
from .ocr_handler import OCR_ENGINE_NAME
from .pdf_text import EXTRACTOR_NAME as PDF_EXTRACTOR


def _flagged_field_names(value):
    # This JSON includes free-text reasons from Requesters. Read only field keys,
    # compare against persisted fields; never serialize the source or its values.
    try:
        items = json.loads(value) if value else []
    except (TypeError, ValueError):
        return set()
    return {item["field_name"] for item in items if isinstance(item, dict)
            and isinstance(item.get("field_name"), str)} if isinstance(items, list) else set()


def correction_workload(db: Session, *, now: datetime | None = None) -> dict:
    """Open Reviewer work only; latest extraction and latest validation revision.

    Priority means persisted conflict/failed blocking check vs review-needed, not
    a manually assigned business SLA. Wait is Reviewer-stage age, not field age.
    """
    now = _utc(now or datetime.now(timezone.utc))
    entries = _current_queue_entries(db)
    latest = _latest_run()
    docs = {}
    flags = {}
    run_ids = {}
    for row in db.execute(select(Document.id, Document.client_id, Document.review_queue, Document.review_status,
                                 Document.triage_field_issues, latest.c.id.label("run_id"))
        .outerjoin(latest, and_(latest.c.document_id == Document.id, latest.c.client_id == Document.client_id,
                               latest.c.rn == 1))
        .where(Document.review_queue.in_((review.READY_FOR_REVIEW, review.NEEDS_CORRECTION)))):
        key = (row.client_id, row.id)
        if entries.get(key, [None])[0] != "reviewer":
            continue
        docs[key] = {"needs_review": row.review_queue == review.NEEDS_CORRECTION or row.review_status == review.RETURNED,
                     "blocking": False, "fields": set(), "conflicts": set(), "flagged_fields": set(),
                     "validation_fields": set(), "run_missing": row.run_id is None}
        if row.run_id is not None:
            run_ids[row.run_id] = key
            flags[row.run_id] = _flagged_field_names(row.triage_field_issues)

    # Restrict queries via a DB-side join to current Reviewer-queue documents. The
    # in-memory current-stage map additionally excludes active worker jobs.
    f = ExtractedField
    for row in db.execute(select(f.id, f.extraction_run_id, f.field_name, f.field_status,
                                 f.corrected_value.is_not(None).label("corrected"))
        .join(latest, and_(latest.c.id == f.extraction_run_id, latest.c.rn == 1))
        .join(Document, and_(Document.id == latest.c.document_id, Document.client_id == latest.c.client_id))
        .where(Document.review_queue.in_((review.READY_FOR_REVIEW, review.NEEDS_CORRECTION)),
               f.field_name != "page_text")):
        key = run_ids.get(row.extraction_run_id)
        if key is None or row.corrected:
            continue
        item = docs[key]
        if row.field_status in ("needs_review", "conflict"):
            item["fields"].add(row.id)
            if row.field_status == "conflict":
                item["conflicts"].add(row.id)
                item["blocking"] = True
        if row.field_name in flags[row.extraction_run_id]:
            item["fields"].add(row.id)
            item["flagged_fields"].add(row.id)

    validation = FieldValidation
    # Match review.current_field_validations: maximum revision per extraction run,
    # including page_text checks in revision selection, not per field.
    current_revision = select(f.extraction_run_id.label("run_id"), func.max(validation.revision).label("revision"))\
        .select_from(f).join(validation, validation.extracted_field_id == f.id).group_by(f.extraction_run_id).subquery()
    for row in db.execute(select(f.id, f.extraction_run_id, validation.status)
        .join(validation, validation.extracted_field_id == f.id)
        .join(current_revision, and_(current_revision.c.run_id == f.extraction_run_id,
                                     current_revision.c.revision == validation.revision))
        .join(latest, and_(latest.c.id == f.extraction_run_id, latest.c.rn == 1))
        .join(Document, and_(Document.id == latest.c.document_id, Document.client_id == latest.c.client_id))
        .where(Document.review_queue.in_((review.READY_FOR_REVIEW, review.NEEDS_CORRECTION)),
               f.field_name != "page_text", validation.status.in_(("failed", "warning")))):
        key = run_ids.get(row.extraction_run_id)
        if key is None:
            continue
        item = docs[key]
        item["fields"].add(row.id)
        item["validation_fields"].add(row.id)
        if row.status == "failed":
            item["blocking"] = True

    dv = DocumentValidation
    # Restrict document findings to the current run and its latest revision.
    run_id = dv.details["extraction_run_id"].as_string()
    doc_revision = select(dv.document_id, run_id.label("run_id"), func.max(dv.revision).label("revision"))\
        .where(run_id.is_not(None)).group_by(dv.document_id, run_id).subquery()
    for row in db.execute(select(latest.c.id.label("run_id"), dv.status,
                                 dv.details["blocking"].as_boolean().label("blocking"))
        .select_from(dv).join(latest, and_(latest.c.document_id == dv.document_id, latest.c.id == run_id, latest.c.rn == 1))
        .join(doc_revision, and_(doc_revision.c.document_id == dv.document_id, doc_revision.c.run_id == run_id,
                                 doc_revision.c.revision == dv.revision))
        .join(Document, and_(Document.id == latest.c.document_id, Document.client_id == latest.c.client_id))
        .where(Document.review_queue.in_((review.READY_FOR_REVIEW, review.NEEDS_CORRECTION)),
               dv.status.in_(("failed", "warning")))):
        key = run_ids.get(row.run_id)
        if key is None:
            continue
        docs[key]["needs_review"] = True
        if row.status == "failed" and row.blocking is not False:
            docs[key]["blocking"] = True

    result = {"reviewer_documents": len(docs), "documents_pending_correction": 0,
              "fields_pending_correction": 0, "conflict_fields": 0, "requester_flagged_fields": 0,
              "fields_with_current_validation_issues": 0, "blocking_priority_documents": 0,
              "review_priority_documents": 0, "reviewer_documents_without_run": 0,
              "known_wait_count": 0, "unknown_wait_count": 0, "oldest_reviewer_wait_seconds": None}
    for key, item in docs.items():
        result["reviewer_documents_without_run"] += int(item["run_missing"])
        if not (item["needs_review"] or item["fields"]):
            continue
        result["documents_pending_correction"] += 1
        result["fields_pending_correction"] += len(item["fields"])
        result["conflict_fields"] += len(item["conflicts"])
        result["requester_flagged_fields"] += len(item["flagged_fields"])
        result["fields_with_current_validation_issues"] += len(item["validation_fields"])
        result["blocking_priority_documents" if item["blocking"] else "review_priority_documents"] += 1
        entered = entries[key][1]
        if entered is None or _utc(entered) > now:
            result["unknown_wait_count"] += 1
        else:
            result["known_wait_count"] += 1
            age = int((now - _utc(entered)).total_seconds())
            result["oldest_reviewer_wait_seconds"] = max(age, result["oldest_reviewer_wait_seconds"] or 0)
    return result


def pages_processed_metrics(db: Session) -> dict:
    """Count persisted OCR page results, NOT pages that merely needed OCR.

    Count distinct (run,page) observations and later attempts separately. Failed
    OCR runs can have no page result, so the exact physical invocation total and
    actual costs/limits are unavailable without provider usage telemetry.
    """
    f, r, j = ExtractedField, ExtractionRun, ProcessingJob
    page_number = f.source_anchor["page_number"]
    pages = {}
    missing_page_identity = 0
    for row in db.execute(select(r.id.label("run_id"), page_number.label("page_number"), f.field_status,
                                 j.attempt_no, j.retry_of_job_id)
        .select_from(f).join(r, r.id == f.extraction_run_id)
        .outerjoin(j, and_(j.id == r.job_id, j.document_id == r.document_id, j.client_id == r.client_id))
        .where(f.field_name == "page_text", f.extraction_method == "ocr", r.finished_at.is_not(None))):
        if not isinstance(row.page_number, int) or isinstance(row.page_number, bool) or row.page_number <= 0:
            missing_page_identity += 1
            continue
        key = (row.run_id, row.page_number)
        info = pages.setdefault(key, {"has_text": False, "attempt_no": row.attempt_no,
                                      "retry_of_job_id": row.retry_of_job_id})
        info["has_text"] |= row.field_status == "present"
    with_text = sum(item["has_text"] for item in pages.values())
    later = sum(item["retry_of_job_id"] is not None or (item["attempt_no"] or 0) > 1 for item in pages.values())
    unknown_attempts = sum(item["attempt_no"] is None for item in pages.values())
    # Unknown failures are not silently assumed to contain zero OCR attempts.
    observed = select(f.id).where(f.extraction_run_id == r.id, f.field_name == "page_text",
                                  f.extraction_method == "ocr").correlate(r).exists()
    no_page_result = db.scalar(select(func.count()).select_from(r).where(
        r.status == "failed", r.extractor_name.in_((OCR_ENGINE_NAME, f"{PDF_EXTRACTOR}+{OCR_ENGINE_NAME}")), ~observed)) or 0
    xml_rows = db.execute(select(r.status, func.count()).select_from(r).join(Document, and_(
        Document.id == r.document_id, Document.client_id == r.client_id))
        .where(Document.mime_type == "application/xml", r.finished_at.is_not(None)).group_by(r.status))
    xml_counts = {status: count for status, count in xml_rows}
    return {"ocr_observed_pages": len(pages), "ocr_pages_with_text": with_text,
            "ocr_pages_without_text": len(pages) - with_text, "ocr_later_attempt_pages": later,
            "ocr_pages_unknown_attempt": unknown_attempts, "ocr_rows_missing_page_identity": missing_page_identity,
            "ocr_failed_runs_without_page_results": no_page_result,
            "ocr_physical_usage_status": "unavailable", "ocr_pilot_limit_status": "unavailable",
            "actual_cost_status": "unavailable", "xml_finished_runs": sum(xml_counts.values()),
            "xml_succeeded_runs": xml_counts.get("succeeded", 0), "xml_failed_runs": xml_counts.get("failed", 0)}


_INTAKE_OUTCOMES = ("accepted", "duplicate", "rejected", "quarantined")
_INTAKE_GROUPS = {
    "corrupt_file": "corrupt_file", "empty_file": "empty_file",
    "unsupported_format": "format", "extension_content_mismatch": "format",
    "archive_not_supported": "format", "active_content": "security", "unsafe_xml": "security",
    "password_protected": "format", "file_too_large": "limit", "too_many_pages": "limit",
    "image_too_large": "limit", "original_storage_unavailable": "storage",
    "original_storage_conflict": "storage", "duplicate_entity_conflict": "duplicate_conflict",
}


def intake_error_metrics(db: Session) -> dict:
    """Initial recorded upload outcomes (not current Submission.outcome, which
    Worker can change later). Excludes replay, forbidden request and no-receipt events.
    """
    a = AuditLog
    outcome = a.after_data["outcome"].as_string()
    code = a.after_data["error_code"].as_string()
    rows = db.execute(select(outcome.label("outcome"), code.label("code"), func.count(), func.max(a.created_at))
        .where(a.action == "document_uploaded", a.entity_type == "submission",
               a.after_data["replay"].as_boolean().is_(False), outcome.in_(_INTAKE_OUTCOMES))
        .group_by(outcome, code))
    counts = dict.fromkeys(_INTAKE_OUTCOMES, 0)
    errors = {}
    for value, err, count, last in rows:
        counts[value] += count
        if value not in ("rejected", "quarantined"):
            continue
        err = err if err in ERRORS else "unknown"
        key = (value, err)
        item = errors.setdefault(key, {"outcome": value, "error_code": err,
                                      "group": _INTAKE_GROUPS.get(err, "unknown"), "count": 0,
                                      "last_error_at": None})
        item["count"] += count
        item["last_error_at"] = _later(item["last_error_at"], last)
    for item in errors.values():
        if item["last_error_at"] is not None:
            item["last_error_at"] = _utc(item["last_error_at"]).isoformat()
    total = sum(counts.values())
    failed = counts["rejected"] + counts["quarantined"]
    return {"scope": "recorded_initial_upload_receipts", "recorded_receipts": total,
            "by_outcome": counts, "rejected_or_quarantined": failed,
            "rejected_or_quarantined_rate_percent": round(100 * failed / total, 2) if total else None,
            "by_error_code": sorted(errors.values(), key=lambda item: (-item["count"], item["error_code"], item["outcome"]))}


def intake_manifest_metrics(db: Session) -> dict:
    """Check recorded receipt/document links, not an imaginary external roster.

    The current manifest endpoint derives from submissions; there is no separate
    expected input inventory. A duplicate may reference a document in another
    batch of the same customer/entity, and rejected uploads may lack documents.
    Neither is a missing receipt. Only aggregate counts leave this service.
    """
    s, d = Submission, Document
    origin_receipt = select(s.id).where(s.document_id == d.id, s.client_id == d.client_id,
                                        s.batch_id == d.batch_id, s.entity_id.is_not_distinct_from(d.entity_id)).correlate(d).exists()
    missing = db.execute(select(d.client_id, d.batch_id, func.count())
                         .where(~origin_receipt).group_by(d.client_id, d.batch_id)).all()
    valid_doc = select(d.id).where(d.id == s.document_id, d.client_id == s.client_id,
                                  d.entity_id.is_not_distinct_from(s.entity_id)).correlate(s).exists()
    bad_links = db.execute(select(s.client_id, s.batch_id, func.count())
                           .where(s.outcome.in_(("accepted", "duplicate")), ~valid_doc)
                           .group_by(s.client_id, s.batch_id)).all()
    total_docs = db.scalar(select(func.count()).select_from(d)) or 0
    total_receipts = db.scalar(select(func.count()).select_from(s)) or 0
    affected_batches = {(client, batch) for client, batch, _ in [*missing, *bad_links]}
    return {"recorded_documents": total_docs, "recorded_submissions": total_receipts,
            "documents_missing_origin_receipt": sum(count for _, _, count in missing),
            "accepted_or_duplicate_receipts_without_valid_document": sum(count for _, _, count in bad_links),
            "batches_with_recorded_link_mismatch": len(affected_batches),
            "expected_input_manifest_status": "unavailable", "external_count_mismatch": None,
            "export_reconciliation_status": "unavailable"}


# Known rule codes from existing field/document/OCR validation modules. New or
# unexpected values are aggregated as unknown until the integration is agreed.
_VALIDATION_CODES = frozenset({
    "amount_non_negative", "amount_valid", "confidence_threshold", "invoice_number_format",
    "invoice_series_format", "invoice_series_year", "issue_date_not_future", "issue_date_valid",
    "no_conflict", "required_present", "tax_id_format", "direction_determined", "no_field_conflicts",
    "related_invoice_date_not_after_issue", "required_fields_present", "tax_breakdown_consistent",
    "totals_consistent", "document_type_identified", "ocr_field_confidence_thresholds",
    "ocr_text_extracted", "pdf_text_layer_available", "whole_document_checks",
})


def validation_issue_metrics(db: Session) -> dict:
    """Recorded current validation checks, not job failures; skipped/not_checked
    are excluded from the rate. Prior revisions do not inflate current failures.
    """
    f, fv, dv = ExtractedField, FieldValidation, DocumentValidation
    latest = _latest_run()
    field_revision = select(f.extraction_run_id.label("run_id"), func.max(fv.revision).label("revision"))\
        .select_from(f).join(fv, fv.extracted_field_id == f.id).group_by(f.extraction_run_id).subquery()
    field_rows = select(literal("field").label("scope"), fv.rule_code.label("code"),
                        fv.status.label("status"), fv.created_at.label("created_at"))\
        .select_from(fv).join(f, f.id == fv.extracted_field_id)\
        .join(field_revision, and_(field_revision.c.run_id == f.extraction_run_id,
                                   field_revision.c.revision == fv.revision))\
        .join(latest, and_(latest.c.id == f.extraction_run_id, latest.c.rn == 1))
    run_id = dv.details["extraction_run_id"].as_string()
    document_revision = select(dv.document_id, run_id.label("run_id"), func.max(dv.revision).label("revision"))\
        .where(run_id.is_not(None)).group_by(dv.document_id, run_id).subquery()
    document_rows = select(literal("document").label("scope"), dv.rule_code.label("code"),
                           dv.status.label("status"), dv.created_at.label("created_at"))\
        .select_from(dv).join(latest, and_(latest.c.document_id == dv.document_id,
                                         latest.c.id == run_id, latest.c.rn == 1))\
        .join(document_revision, and_(document_revision.c.document_id == dv.document_id,
                                      document_revision.c.run_id == run_id,
                                      document_revision.c.revision == dv.revision))
    combined = union_all(field_rows, document_rows).subquery()
    scopes = {scope: {"evaluated_checks": 0, "failed_checks": 0, "warning_checks": 0,
                       "not_evaluated_checks": 0} for scope in ("field", "document")}
    errors = {}
    for scope, code, status, count, last in db.execute(select(
        combined.c.scope, combined.c.code, combined.c.status, func.count(), func.max(combined.c.created_at))
        .group_by(combined.c.scope, combined.c.code, combined.c.status)):
        target = scopes[scope]
        if status not in ("passed", "failed", "warning"):
            target["not_evaluated_checks"] += count
            continue
        target["evaluated_checks"] += count
        if status == "passed":
            continue
        target["failed_checks" if status == "failed" else "warning_checks"] += count
        code = code if code in _VALIDATION_CODES else "unknown"
        item = errors.setdefault((scope, code, status), {"scope": scope, "rule_code": code, "status": status,
                                                        "count": 0, "last_issue_at": None})
        item["count"] += count
        item["last_issue_at"] = _later(item["last_issue_at"], last)
    for target in scopes.values():
        n = target["evaluated_checks"]
        target["failure_rate_percent"] = round(100 * target["failed_checks"] / n, 2) if n else None
    for item in errors.values():
        if item["last_issue_at"] is not None:
            item["last_issue_at"] = _utc(item["last_issue_at"]).isoformat()
    return {"scope": "latest_validation_revision_of_latest_extraction_per_document", "by_scope": scopes,
            "by_rule_code": sorted(errors.values(), key=lambda item: (-item["count"], item["scope"],
                                                                      item["rule_code"], item["status"]))}
