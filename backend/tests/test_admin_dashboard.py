import pytest
from tests.authz_world import ADMIN, bearer, build_world


@pytest.fixture()
def world(api):
    return build_world(api)


def test_g4t108_admin_dashboard_aggregate_only(api, world):
    response = api.get("/admin/dashboard", headers=bearer(ADMIN))
    assert response.status_code == 200

    data = response.json()

    assert set(data) == {
        "total_documents",
        "total_batches",
        "total_engagements",
        "processed_documents",
        "failed_documents",
        "failed_jobs",
        "retry_jobs",
        "document_status",
        "job_status",
        "trend",
        "timezone",
        "operations",
    }

    assert data["total_documents"] > 0
    assert data["total_engagements"] > 0
    assert len(data["trend"]) == 7

    operations = data["operations"]
    assert set(operations) == {"calculated_at", "queue_age", "bottleneck", "processing_errors",
                               "intake_errors", "validation_issues", "correction_workload",
                               "pages_processed", "intake_manifest", "export_reconciliation"}
    assert operations["processing_errors"]["failed_attempts"] == 1
    assert operations["processing_errors"]["failure_rate_percent"] == 25.0
    assert operations["intake_manifest"]["recorded_documents"] == data["total_documents"]
    assert operations["export_reconciliation"]["status"] == "unavailable"
    assert operations["export_reconciliation"]["mismatched_rows"] is None
    assert all(row["known_overdue_count"] is None for row in operations["queue_age"])
    assert all(row["count"] == row["known_age_count"] + row["unknown_age_count"]
               for row in operations["queue_age"])
    assert "document_id" not in str(operations)
    ages = [row["oldest_age_seconds"] for row in operations["queue_age"]
            if row["oldest_age_seconds"] is not None]
    assert operations["bottleneck"]["oldest_known_age_seconds"] == max(ages, default=None)

    for day in data["trend"]:
        assert set(day) == {
            "date", "received", "succeeded_jobs",
            "failed_jobs", "retries"
        }


@pytest.mark.parametrize("user", ["req-a", "rev-a", "mgr-a"])
def test_g4t108_non_admin_dashboard_denied(api, world, user):
    response = api.get("/admin/dashboard", headers=bearer(user))
    assert response.status_code == 403


@pytest.mark.parametrize("suffix", ["", "/original", "/extraction", "/review"])
def test_g4t108_admin_global_document_access(api, world, suffix):
    doc_id = world["doc_req_a"]
    path = f"/documents/{doc_id}{suffix}"

    for user in ("rev-a", ADMIN):
        allowed = api.get(path, headers=bearer(user))
        assert allowed.status_code == 200, allowed.text

    denied = api.get(path, headers=bearer("mgr-b"))
    assert denied.status_code == 404


def test_g4t115_internal_queue_age_uses_workflow_transition(api, world):
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import select

    from app import review
    from app.admin_metrics import queue_age_metrics
    from app.db import SessionLocal
    from app.domain_models import AuditLog
    from app.models import Document, ProcessingJob

    now = datetime.now(timezone.utc) + timedelta(minutes=10)
    with SessionLocal() as db:
        doc = db.get(Document, world["doc_req_a"])
        job = db.get(ProcessingJob, world["job_req_a"])
        job.finished_at = now - timedelta(hours=8)
        db.commit()
        initial = {row["stage"]: row for row in queue_age_metrics(db, now=now)}
        assert initial["requester_triage"]["count"] >= 1
        assert initial["requester_triage"]["oldest_age_seconds"] >= 8 * 3600
        assert initial["requester_triage"]["known_overdue_count"] is None

        def move(queue, status, hours_ago):
            cid = review.set_review_state(db, doc, actor="review-test", action="review_status_changed",
                                          queue=queue, status=status, reason="test transition")
            db.flush()
            event = db.scalar(select(AuditLog).where(AuditLog.correlation_id == cid))
            event.created_at = now - timedelta(hours=hours_ago)
            db.commit()

        doc.triage_decision = review.ACCEPT
        move(review.READY_FOR_REVIEW, None, 6)
        move(None, review.WAITING_MANAGER_APPROVAL, 4)
        em = {row["stage"]: row for row in queue_age_metrics(db, now=now, overdue_after_seconds=3600)}
        assert em["em_approval"]["count"] == 1
        assert em["em_approval"]["oldest_age_seconds"] == 4 * 3600
        assert em["em_approval"]["known_overdue_count"] == 1
        move(review.NEEDS_CORRECTION, review.RETURNED, 2)
        move(review.READY_FOR_REVIEW, review.IN_REVIEW, 1)
        # A draft save / change within Reviewer queues must not reset stage age.
        stages = {row["stage"]: row for row in queue_age_metrics(db, now=now, overdue_after_seconds=3600)}
        assert stages["em_approval"]["count"] == 0
        assert stages["reviewer"]["count"] == 1
        assert stages["reviewer"]["oldest_age_seconds"] == 2 * 3600
        assert stages["reviewer"]["known_overdue_count"] == 1
        assert stages["requester_triage"]["count"] == initial["requester_triage"]["count"] - 1

        # Old records may have workflow status without a corresponding audit entry.
        legacy = db.get(Document, world["doc_req_a2"])
        legacy.triage_decision = review.ACCEPT
        legacy.review_queue = review.READY_FOR_REVIEW
        legacy.review_status = review.IN_REVIEW
        db.commit()
        stages = {row["stage"]: row for row in queue_age_metrics(db, now=now)}
        assert stages["reviewer"]["count"] == 2
        assert stages["reviewer"]["unknown_age_count"] == 1
        assert stages["reviewer"]["oldest_age_seconds"] == 2 * 3600


def test_g4t115_internal_error_metrics_aggregate_and_safe(api, world):
    from app.admin_metrics import processing_error_metrics
    from app.db import SessionLocal
    from app.models import ProcessingJob

    with SessionLocal() as db:
        metrics = processing_error_metrics(db)
        assert metrics["terminal_attempts"] == 4
        assert metrics["failed_attempts"] == 1
        assert metrics["failure_rate_percent"] == 25.0
        assert metrics["retry_attempts"] == 0
        assert metrics["by_error_code"][0]["error_code"] == "internal_error"
        assert metrics["by_error_code"][0]["last_error_at"] is not None
        job = db.get(ProcessingJob, world["job_dlq"])
        job.error_code = "unclassified-private-value"
        job.error_message = "secret document text"
        db.commit()
        sanitized = processing_error_metrics(db)
        assert sanitized["by_error_code"][0]["error_code"] == "unknown"
        assert "unclassified-private-value" not in str(sanitized)
        assert "secret document text" not in str(sanitized)


def test_g4t115_internal_empty_metrics(api):
    from app.admin_metrics import processing_error_metrics, queue_age_metrics
    from app.db import SessionLocal

    with SessionLocal() as db:
        assert all(row["count"] == 0 and row["oldest_age_seconds"] is None
                   for row in queue_age_metrics(db))
        metrics = processing_error_metrics(db)
        assert metrics["terminal_attempts"] == 0
        assert metrics["failure_rate_percent"] is None
        assert metrics["by_error_code"] == []
        from app.admin_workload import correction_workload, intake_error_metrics, intake_manifest_metrics, pages_processed_metrics, validation_issue_metrics
        assert correction_workload(db)["documents_pending_correction"] == 0
        assert intake_error_metrics(db)["rejected_or_quarantined_rate_percent"] is None
        assert intake_manifest_metrics(db)["expected_input_manifest_status"] == "unavailable"
        assert pages_processed_metrics(db)["ocr_observed_pages"] == 0
        assert validation_issue_metrics(db)["by_scope"]["field"]["failure_rate_percent"] is None


def test_g4t115_correction_uses_current_revision_and_no_raw_values(api, world):
    import json
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import delete, select

    from app import review
    from app.admin_workload import correction_workload, validation_issue_metrics
    from app.db import SessionLocal
    from app.domain_models import AuditLog, DocumentValidation, ExtractedField, FieldValidation
    from app.models import Document

    now = datetime.now(timezone.utc) + timedelta(minutes=10)
    with SessionLocal() as db:
        doc = db.get(Document, world["doc_req_a"])
        run = review.latest_run(db, doc.id)
        fields = [f for f in review.run_fields(db, run) if f.field_name != "page_text"]
        assert len(fields) >= 5
        ids = [f.id for f in fields]
        db.execute(delete(FieldValidation).where(FieldValidation.extracted_field_id.in_(ids)))
        db.execute(delete(DocumentValidation).where(DocumentValidation.document_id == doc.id))
        for field in fields:
            field.field_status = "present"
            field.corrected_value = None
        conflict, flagged, corrected, stale, invalid = fields[:5]
        conflict.field_status = "conflict"
        corrected.field_status = "needs_review"
        corrected.corrected_value = "private corrected value"
        doc.triage_decision = review.INVALID
        doc.triage_field_issues = json.dumps([{"field_name": flagged.field_name, "reason": "private reason"}])
        db.add_all([
            FieldValidation(extracted_field_id=stale.id, revision=0, rule_code="fixture", status="failed"),
            FieldValidation(extracted_field_id=stale.id, revision=1, rule_code="fixture", status="passed"),
            FieldValidation(extracted_field_id=invalid.id, revision=1, rule_code="fixture", status="failed"),
            FieldValidation(extracted_field_id=invalid.id, revision=1, rule_code="fixture-second", status="warning"),
            DocumentValidation(document_id=doc.id, validation_scope="whole_document", rule_code="fixture-doc",
                               status="failed", revision=0, details={"extraction_run_id": run.id}),
            DocumentValidation(document_id=doc.id, validation_scope="whole_document", rule_code="fixture-doc",
                               status="passed", revision=1, details={"extraction_run_id": run.id}),
        ])
        cid = review.set_review_state(db, doc, actor="test", action="review_queue_changed",
                                      queue=review.NEEDS_CORRECTION, status=None, reason="private note")
        db.flush()
        db.scalar(select(AuditLog).where(AuditLog.correlation_id == cid)).created_at = now - timedelta(hours=2)
        db.commit()
        metrics = correction_workload(db, now=now)
        assert metrics["documents_pending_correction"] == 1
        assert metrics["fields_pending_correction"] == 3
        assert metrics["conflict_fields"] == 1
        assert metrics["requester_flagged_fields"] == 1
        assert metrics["fields_with_current_validation_issues"] == 1
        assert metrics["blocking_priority_documents"] == 1
        assert metrics["oldest_reviewer_wait_seconds"] == 7200
        assert "private" not in str(metrics)
        checks = validation_issue_metrics(db)
        unknown = {(row["scope"], row["status"]): row["count"] for row in checks["by_rule_code"] if row["rule_code"] == "unknown"}
        assert unknown.get(("field", "failed")) == 1  # old failed revision excluded
        assert unknown.get(("field", "warning")) == 1
        assert ("document", "failed") not in unknown
        assert "fixture-second" not in str(checks)
        review.set_review_state(db, doc, actor="test", action="review_status_changed",
                                queue=None, status=review.WAITING_MANAGER_APPROVAL, reason="submitted")
        db.commit()
        assert correction_workload(db, now=now)["documents_pending_correction"] == 0


def test_g4t115_pages_count_persisted_ocr_not_needed_pages(api, world):
    from datetime import datetime, timedelta, timezone
    from io import BytesIO

    from pypdf import PdfWriter

    from app import jobs
    from app.admin_workload import pages_processed_metrics
    from app.db import SessionLocal
    from app.domain_models import ExtractedField, ExtractionRun
    from app.models import Document, ProcessingJob
    from app.ocr_handler import OCR_ENGINE_NAME
    from app.pdf_text import EXTRACTOR_NAME
    from tests.authz_world import upload

    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=72, height=72)
    buffer = BytesIO()
    writer.write(buffer)
    response = upload(api, "req-a", world["batch_a1"], "usage.pdf", buffer.getvalue())
    assert response.status_code == 201, response.text
    doc_id = response.json()["document_id"]
    now = datetime.now(timezone.utc) + timedelta(minutes=1)
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        first = jobs.claim_next(db, "test-ocr", now=now)
        assert first.document_id == doc_id
        def add_run(job, status, attempts):
            run = ExtractionRun(client_id=doc.client_id, document_id=doc.id, job_id=job.id if job else None,
                                extractor_name=f"{EXTRACTOR_NAME}+{OCR_ENGINE_NAME}", status=status,
                                finished_at=now, metadata_json={"ocr_pages": [1, 2, 3]})
            db.add(run)
            db.flush()
            for page, method, field_status in attempts:
                db.add(ExtractedField(extraction_run_id=run.id, field_name="page_text", field_status=field_status,
                                      extraction_method=method, source_anchor={"page_number": page},
                                      raw_value="private OCR text"))
        add_run(first, "succeeded", [(1, "ocr", "present"), (1, "ocr", "present"),
                                     (2, "ocr", "missing"), (3, "pdf_text", "missing")])
        jobs.succeed(db, first, processor_version="fixture", now=now)
        second = jobs.enqueue(db, doc)
        claimed = jobs.claim_next(db, "test-ocr", now=now + timedelta(seconds=1))
        assert claimed.id == second.id
        add_run(second, "succeeded", [(1, "ocr", "present")])
        jobs.succeed(db, second, processor_version="fixture", now=now)
        add_run(None, "failed", [])
        db.commit()
        metrics = pages_processed_metrics(db)
        assert metrics["ocr_observed_pages"] == 3
        assert metrics["ocr_pages_with_text"] == 2
        assert metrics["ocr_pages_without_text"] == 1
        assert metrics["ocr_later_attempt_pages"] == 1
        assert metrics["ocr_failed_runs_without_page_results"] == 1
        assert metrics["xml_finished_runs"] >= 3
        assert metrics["actual_cost_status"] == "unavailable"
        assert metrics["ocr_physical_usage_status"] == "unavailable"
        assert "private OCR text" not in str(metrics)


def test_g4t115_intake_and_manifest_distinguish_duplicate_missing_and_bad_format(api, world):
    from sqlalchemy import delete

    from app.admin_workload import intake_error_metrics, intake_manifest_metrics
    from app.db import SessionLocal
    from app.models import Document, Submission
    from tests.authz_world import INVOICE_1, invoice, upload

    duplicate = upload(api, "req-a-e2", world["batch_a2"], INVOICE_1, invoice(INVOICE_1))
    assert duplicate.status_code == 200, duplicate.text
    bad = upload(api, "req-a", world["batch_a1"], "invalid.txt", b"test input is not a supported format")
    assert bad.status_code == 415, bad.text
    with SessionLocal() as db:
        intake = intake_error_metrics(db)
        assert intake["recorded_receipts"] == 6
        assert intake["by_outcome"] == {"accepted": 4, "duplicate": 1, "rejected": 1, "quarantined": 0}
        assert intake["rejected_or_quarantined_rate_percent"] == 16.67
        assert intake["by_error_code"][0]["error_code"] == "unsupported_format"
        initial = intake_manifest_metrics(db)
        assert initial["documents_missing_origin_receipt"] == 0
        assert initial["accepted_or_duplicate_receipts_without_valid_document"] == 0
        assert initial["expected_input_manifest_status"] == "unavailable"
        assert initial["external_count_mismatch"] is None
        doc = db.get(Document, world["doc_req_a2"])
        db.execute(delete(Submission).where(Submission.document_id == doc.id, Submission.batch_id == doc.batch_id))
        db.add(Submission(client_id=doc.client_id, entity_id=doc.entity_id, batch_id=doc.batch_id,
                          idempotency_key="fixture-bad-link", file_name="private-file.xml", size=1,
                          actor="fixture", outcome="accepted", document_id=None))
        db.commit()
        metrics = intake_manifest_metrics(db)
        assert metrics["documents_missing_origin_receipt"] == 1
        assert metrics["accepted_or_duplicate_receipts_without_valid_document"] == 1
        assert metrics["batches_with_recorded_link_mismatch"] == 1
        assert metrics["export_reconciliation_status"] == "unavailable"
        assert "private-file" not in str(metrics)
        # Audit-based initial outcome metrics do not change with a later deletion or mutation.
        assert intake_error_metrics(db) == intake


def test_g4t115_internal_retry_is_worker_backlog_not_requester(api, world):
    from datetime import datetime, timedelta, timezone

    from app import jobs
    from app.admin_metrics import processing_error_metrics, queue_age_metrics
    from app.db import SessionLocal
    from app.models import ProcessingJob

    now = datetime.now(timezone.utc) + timedelta(minutes=10)
    with SessionLocal() as db:
        before = {row["stage"]: row for row in queue_age_metrics(db, now=now)}
        dead = db.get(ProcessingJob, world["job_dlq"])
        retry, created = jobs.retry_dead_letter(db, dead, now=now - timedelta(minutes=5))
        assert created
        retry.created_at = now - timedelta(minutes=5)
        db.commit()
        queued = {row["stage"]: row for row in queue_age_metrics(db, now=now)}
        assert queued["worker_queued"]["count"] == 1
        assert queued["worker_queued"]["oldest_age_seconds"] == 300
        assert queued["requester_triage"]["count"] == before["requester_triage"]["count"]
        assert queued["processing_error"]["count"] == before["processing_error"]["count"] - 1
        errors = processing_error_metrics(db)
        assert errors["retry_attempts"] == 1
        assert errors["terminal_attempts"] == 4  # queued attempt isn't a completed attempt
        claimed = jobs.claim_next(db, "test-worker", now=now - timedelta(seconds=45))
        assert claimed.id == retry.id
        db.commit()
        running = {row["stage"]: row for row in queue_age_metrics(db, now=now)}
        assert running["worker_queued"]["count"] == 0
        assert running["worker_running"]["count"] == 1
        assert running["worker_running"]["oldest_age_seconds"] == 45


def test_g4t115_audit_metadata_filters_sources_and_access(api, world):
    import json
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from app.admin_audit_query import admin_audit_page
    from app.auth import load_user
    from app.db import SessionLocal
    from app.domain_models import AuditLog, SystemAuditLog
    from app.errors import ApiError
    from app.system_settings import SystemSettingAuditLog

    now = datetime.now(timezone.utc) + timedelta(minutes=1)
    marker = "DO-NOT-LEAK-test-only"
    obj = world["doc_req_a"]
    cid = str(uuid4())
    with SessionLocal() as db:
        admin = load_user(db, ADMIN)
        original = admin_audit_page(db, admin, limit=200)
        assert {"document_uploaded", "job_completed", "role_granted"} <= {
            item["action"] for item in original["items"]
        }
        # Seed distinct persisted events with deliberately sensitive payloads.
        # The query must never select/return the raw payloads.
        db.add_all([
            AuditLog(client_id=world["client"]["A"], entity_type="document",
                     entity_id=obj, action="field_corrected", actor="audit_actor",
                     correlation_id=cid, before_data={"raw_text": marker},
                     after_data={"outcome": "success", "new_value": marker}, created_at=now),
            AuditLog(client_id=world["client"]["A"], entity_type="document",
                     entity_id=obj, action="batch_approved", actor="auditXactor",
                     after_data={"outcome": marker, "token": marker}, created_at=now),
            SystemAuditLog(actor="audit_actor", target_user_id="demo.reviewer",
                           action="user_locked", outcome="denied", correlation_id=str(uuid4()),
                           details={"password": marker}, created_at=now),
            SystemSettingAuditLog(actor="audit_actor", setting_key="ocr_timeout_seconds",
                                  old_value=marker, new_value=marker,
                                  correlation_id=str(uuid4()), created_at=now),
        ])
        db.commit()
        filters = dict(actor="audit_actor", start=now, end=now + timedelta(seconds=1))
        page = admin_audit_page(db, admin, **filters, limit=2)
        second = admin_audit_page(db, admin, **filters, limit=2, offset=2)
        items = page["items"] + second["items"]
        assert page["total"] == 3
        assert len(items) == len({i["id"] for i in items}) == 3
        assert {i["source"] for i in items} == {"tenant", "account", "setting"}
        assert {i["action"] for i in items} == {"field_corrected", "user_locked", "system_setting_updated"}
        assert {i["outcome"] for i in items} == {"success", "denied"}
        assert all(set(i) == {"source", "id", "created_at", "actor", "action", "object_type",
                              "object_id", "client_id", "correlation_id", "outcome"} for i in items)
        assert marker not in json.dumps(items)
        assert admin_audit_page(db, admin, **filters, action="field_corrected",
                                object_type="document", object_id=obj)["items"][0]["correlation_id"] == cid
        assert admin_audit_page(db, admin, actor="audit_actor", end=now)["total"] == 0
        assert admin_audit_page(db, admin, actor="AUDIT_ACTOR")["total"] == 3
        assert admin_audit_page(db, admin, actor="%")["total"] == 0
        other = admin_audit_page(db, admin, actor="auditXactor")
        assert other["items"][0]["outcome"] == "unknown"
        assert marker not in json.dumps(other)
        assert admin_audit_page(db, admin, actor="missing-actor")["items"] == []
        with pytest.raises(ValueError, match="invalid_pagination"):
            admin_audit_page(db, admin, limit=201)
        with pytest.raises(ValueError, match="invalid_time_range"):
            admin_audit_page(db, admin, start=now, end=now)
        for uid in ("req-a", "rev-a", "mgr-a"):
            with pytest.raises(ApiError) as exc:
                admin_audit_page(db, load_user(db, uid))
            assert exc.value.code == "forbidden"


def test_g4t115_health_real_db_local_storage_worker_evidence(api, world, tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.admin_health import admin_system_health
    from app.auth import load_user
    from app.db import SessionLocal
    from app.errors import ApiError
    from app.models import ProcessingJob
    from app.storage import LocalWriteOnceStore

    now = datetime.now(timezone.utc)
    monkeypatch.delenv("OCR_ENABLED", raising=False)
    store = LocalWriteOnceStore(str(tmp_path))
    with SessionLocal() as db:
        admin = load_user(db, ADMIN)
        requester = load_user(db, "req-a")
        job = db.get(ProcessingJob, world["job_req_a"])
        job.status = "running"
        job.started_at = now - timedelta(minutes=10)
        job.finished_at = None
        job.lease_expires_at = now - timedelta(seconds=1)
        db.commit()
    result = admin_system_health(admin, session_factory=SessionLocal, store=store)
    parts = {item["component"]: item for item in result["components"]}
    assert parts["database"]["status"] == "healthy"
    assert parts["database"]["latency_ms"] >= 0
    assert parts["storage"]["status"] == "healthy"
    assert parts["storage"]["scope"] == "api_local_directory_read"
    assert parts["ocr"]["status"] == "unavailable"
    assert parts["worker"]["status"] == "unavailable"
    assert parts["worker"]["last_activity_at"]
    assert parts["worker"]["expired_leases"] == 1
    assert parts["worker"]["running_jobs"] == 1
    assert result["backup"]["last_backup_at"] is None
    assert result["backup"]["last_restore_verified_at"] is None
    assert all(item["uptime_percent"] is None and item["error_rate"] is None for item in parts.values())
    assert not list(tmp_path.iterdir())
    missing = admin_system_health(admin, session_factory=SessionLocal,
                                  store=LocalWriteOnceStore(str(tmp_path / "missing")))
    assert missing["components"][-1]["status"] == "unavailable"
    assert not (tmp_path / "missing").exists()
    with pytest.raises(ApiError) as exc:
        admin_system_health(requester, session_factory=SessionLocal, store=store)
    assert exc.value.code == "forbidden"


def test_g4t115_health_probe_failures_are_safe_and_not_green(monkeypatch):
    import json
    from types import SimpleNamespace

    from app import admin_health
    from app.auth import User
    from app.storage import S3WriteOnceStore

    marker = "SECRET-DSN-OR-PROVIDER-ERROR"
    admin = User(ADMIN, system_roles={"administrator"})

    def failed_db():
        raise RuntimeError(marker)

    def failed_ocr():
        raise RuntimeError(marker)

    def config_ok(**kwargs):
        assert kwargs == {"Bucket": "test-bucket"}
        return {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled",
                "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 30}}}}

    store = S3WriteOnceStore("test-bucket", client=SimpleNamespace(get_object_lock_configuration=config_ok))
    monkeypatch.setenv("OCR_ENABLED", "1")
    monkeypatch.setattr(admin_health, "_ocr_check", failed_ocr)
    result = admin_health.admin_system_health(admin, session_factory=failed_db, store=store)
    parts = {item["component"]: item for item in result["components"]}
    assert parts["database"]["status"] == "unhealthy"
    assert parts["worker"]["status"] == "unavailable"
    assert parts["ocr"]["status"] == "unhealthy"
    assert parts["storage"]["status"] == "healthy"
    assert marker not in json.dumps(result)

    # Missing lock is a real probe failure, not an optimistic green status.
    store.client.get_object_lock_configuration = lambda **kw: {
        "ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled",
                                    "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 30}}}
    }
    result = admin_health.admin_system_health(admin, session_factory=failed_db, store=store)
    assert result["components"][-1]["status"] == "unhealthy"

    def failed_s3(**kwargs):
        raise RuntimeError(marker)

    store.client.get_object_lock_configuration = failed_s3
    result = admin_health.admin_system_health(admin, session_factory=failed_db, store=store)
    assert result["components"][-1]["status"] == "unhealthy"
    assert marker not in json.dumps(result)



def test_g4t115_dashboard_threshold_and_empty_api(api):
    from app.db import SessionLocal
    from app.models import UserAccount, UserSystemRole

    with SessionLocal() as db:
        db.add(UserAccount(user_id=ADMIN, display_name=ADMIN, is_active=True))
        db.flush()
        db.add(UserSystemRole(user_id=ADMIN, role="administrator", granted_by="test"))
        db.commit()
    headers = bearer(ADMIN)
    response = api.get("/admin/dashboard", headers=headers)
    assert response.status_code == 200
    operations = response.json()["operations"]
    assert operations["processing_errors"]["failure_rate_percent"] is None
    assert operations["bottleneck"] == {"oldest_known_age_seconds": None, "stages": [], "roles": []}
    assert operations["pages_processed"]["ocr_observed_pages"] == 0
    assert operations["pages_processed"]["actual_cost_status"] == "unavailable"
    assert all(row["count"] == 0 and row["known_overdue_count"] is None
               for row in operations["queue_age"])
    response = api.get("/admin/dashboard", headers=headers, params={"overdue_after_seconds": 3600})
    assert response.status_code == 200
    assert all(row["overdue_after_seconds"] == 3600 and row["known_overdue_count"] == 0
               for row in response.json()["operations"]["queue_age"])
    assert api.get("/admin/dashboard", headers=headers, params={"overdue_after_seconds": 0}).status_code == 422


def test_g4t115_audit_http_filters_metadata_only(api, world):
    headers = bearer(ADMIN)
    response = api.get("/admin/audit-logs", headers=headers, params={"action": "document_uploaded", "limit": 1})
    assert response.status_code == 200
    data = response.json()
    assert data["total"] > 0 and len(data["items"]) == 1
    assert data["items"][0]["action"] == "document_uploaded"
    assert set(data["items"][0]) == {"source", "id", "created_at", "actor", "action", "object_type",
                                     "object_id", "client_id", "correlation_id", "outcome"}
    assert response.headers["Cache-Control"] == "no-store"
    response = api.get("/admin/audit-logs", headers=headers,
                       params={"action": "document_uploaded", "offset": data["total"]})
    assert response.status_code == 200 and response.json()["items"] == []
    response = api.get("/admin/audit-logs", headers=headers, params={"actor": "does-not-exist-user"})
    assert response.status_code == 200 and response.json()["total"] == 0
    for params in ({"limit": 201}, {"offset": -1}, {"actor": "   "}, {"start": "invalid"},
                   {"start": "2026-12-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"}):
        assert api.get("/admin/audit-logs", headers=headers, params=params).status_code == 422


def test_g4t115_health_http_actual_store(api, world, tmp_path, monkeypatch):
    from app import main
    from app.storage import LocalWriteOnceStore

    monkeypatch.delenv("OCR_ENABLED", raising=False)
    monkeypatch.setattr(main, "store", LocalWriteOnceStore(str(tmp_path)))
    response = api.get("/admin/system-health", headers=bearer(ADMIN))
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    data = response.json()
    parts = {item["component"]: item for item in data["components"]}
    assert parts["database"]["status"] == "healthy"
    assert parts["storage"]["status"] == "healthy"
    assert parts["ocr"]["status"] == "unavailable"
    assert parts["worker"]["status"] == "unavailable"
    assert parts["worker"]["reason"] == "no_heartbeat"
    assert data["backup"]["last_backup_at"] is None
    assert data["backup"]["last_restore_verified_at"] is None
    assert not list(tmp_path.iterdir())


def test_g4t115_operations_routes_admin_only(api, world, monkeypatch):
    from app import admin_api

    def must_not_query_or_probe(*args, **kwargs):
        pytest.fail("unauthorized requests must not reach operational queries or probes")

    monkeypatch.setattr(admin_api, "admin_system_health", must_not_query_or_probe)
    monkeypatch.setattr(admin_api, "admin_audit_page", must_not_query_or_probe)
    monkeypatch.setattr(admin_api, "_operations", must_not_query_or_probe)
    for path in ("/admin/dashboard", "/admin/audit-logs", "/admin/system-health"):
        assert api.get(path).status_code == 401
        for uid in ("req-a", "rev-a", "mgr-a"):
            assert api.get(path, headers=bearer(uid)).status_code == 403
