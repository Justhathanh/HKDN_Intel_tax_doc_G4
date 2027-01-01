"""G4T-8/36/37/58: integration and regression tests on synthetic evidence."""
import hashlib
import io
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from app import main, jobs, safety
from app.db import SessionLocal, engine
from app.domain_models import AuditLog, ApprovalRecord, ReviewCase, ReviewChange
from app.models import Document, ProcessingJob, StateEvent
from app.storage import LocalWriteOnceStore, OriginalExists, S3WriteOnceStore, StorageIntegrityError
from app.worker import process_one
from tests.authz_world import ADMIN, INVOICE_1, bearer, build_world, invoice, upload


@pytest.fixture
def world(api):
    return build_world(api)


def events(cid):
    with SessionLocal() as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.correlation_id == cid)))


def test_access_search_and_download_tenant_scope(api, world):
    w = world
    doc = w["doc_req_a"]
    download = f"/documents/{doc}/original"
    assert api.get(download, headers=bearer(ADMIN)).status_code == 200  # can thiệp khi có sự cố (chốt 31/12)
    for outsider in ("req-a2", "rev-a-e2", "mgr-b"):
        assert api.get(download, headers=bearer(outsider)).status_code == 404
        assert api.get(f"/documents/{doc}/integrity", headers=bearer(outsider)).status_code == 404
        result = api.get("/documents", headers=bearer(outsider))
        assert doc not in {r["document_id"] for r in result.json()}
    assert api.get(download, headers=bearer(ADMIN)).status_code == 200
    assert api.get(f"/documents/{doc}/integrity", headers=bearer(ADMIN)).status_code == 200
    own = api.get(download, headers=bearer("req-a"))
    assert own.status_code == 200 and own.content == invoice(INVOICE_1)
    assert own.headers["content-disposition"].startswith("attachment")
    assert own.headers["cache-control"] == "no-store"
    assert events(own.headers["x-correlation-id"])[0].action == "original_downloaded"
    check = api.get(f"/documents/{doc}/integrity", headers=bearer("rev-a"))
    assert check.json()["signature_status"] == "not_verified"
    assert check.json()["integrity"] == "verified"


def test_duplicate_scope_and_idempotency_conflict(api, world):
    w = world
    data = b"<safe>private-marker</safe>"
    key = str(uuid4())
    first = api.post(f"/batches/{w['batch_a1']}/documents", files={"file": ("private-a.xml", data)},
                     headers={**bearer("req-a"), "Idempotency-Key": key})
    assert first.status_code == 201
    cid = first.headers["x-correlation-id"]
    assert {"document_uploaded", "original_preserved", "job_queued", "document_state_changed"} <= {
        x.action for x in events(cid)}
    replay = api.post(f"/batches/{w['batch_a2']}/documents", files={"file": ("same.xml", data)},
                     headers={**bearer("req-a-e2"), "Idempotency-Key": key})
    assert replay.status_code == 409 and replay.json()["document_id"] is None
    dup = upload(api, "req-a-e2", w["batch_a2"], "public-b.xml", data)
    assert dup.status_code == 200
    assert dup.json()["document_id"] == first.json()["document_id"]
    found = api.get("/documents", headers=bearer("rev-a-e2"), params={"q": "public-b"}).json()
    assert len(found) == 1 and found[0]["batch_id"] == w["batch_a2"]
    assert found[0]["file_name"] == "public-b.xml"
    assert api.get("/documents", headers=bearer("rev-a-e2"), params={"q": "private-a"}).json() == []
    other = upload(api, "req-b", w["batch_b1"], "b.xml", data)
    assert other.status_code == 201 and other.json()["document_id"] != dup.json()["document_id"]
    assert not any(e.action == "original_preserved" for e in events(dup.headers["x-correlation-id"]))


@pytest.mark.parametrize("delete", [False, True])
def test_tampered_and_missing_original_blocked_and_audited(api, world, delete):
    doc_id = world["doc_req_a"]
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        path = main.store.root / doc.storage_key
    if delete:
        path.unlink()
    else:
        path.write_bytes(b"tampered private text")
    bad = api.get(f"/documents/{doc_id}/original", headers=bearer("rev-a"))
    assert bad.status_code == 409
    assert bad.json()["error_code"] == ("original_missing" if delete else "original_tampered")
    assert "tampered private text" not in bad.text
    rows = events(bad.headers["x-correlation-id"])
    assert any(x.action == "integrity_failure" and x.client_id == world["client"]["A"] for x in rows)
    if not delete:
        assert path.read_bytes() == b"tampered private text"
    else:
        assert not path.exists()


def test_safe_upload_audit_and_quarantine(api, world):
    w = world
    bad = upload(api, "req-a", w["batch_a1"], "PRIVATE_FILENAME.xml",
                 b'<!DOCTYPE foo [<!ENTITY x SYSTEM "file:///PRIVATE_PATH">]><foo>&x;</foo>')
    assert bad.status_code == 422
    rows = events(bad.headers["x-correlation-id"])
    assert any(e.action == "document_uploaded" and e.after_data["outcome"] == "quarantined" for e in rows)
    assert "PRIVATE" not in str([e.after_data for e in rows])
    doc_id = bad.json()["document_id"]
    assert api.get(f"/documents/{doc_id}/original", headers=bearer("req-a")).status_code == 422
    with SessionLocal() as db:
        assert db.scalar(select(ProcessingJob).where(ProcessingJob.document_id == doc_id)) is None


def test_worker_integrity_failure_never_calls_processor(api, world):
    r = upload(api, "req-a", world["batch_a1"], "tamper.xml", b"<test>original</test>")
    with SessionLocal() as db:
        doc = db.get(Document, r.json()["document_id"])
        path = main.store.root / doc.storage_key
    path.write_bytes(b"<test>changed</test>")
    called = []
    job_id = process_one(SessionLocal, main.store, "security-test", processor=lambda *_: called.append(True))
    assert not called
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        assert job.error_code == "original_tampered" and job.status == "dead_letter"
        cid = job.correlation_id
    assert {"integrity_failure", "job_failed", "job_started"} <= {x.action for x in events(cid)}


def test_review_and_approval_hooks_are_transactional_and_redacted(api, world):
    # Review API is not present on this snapshot; test actual ORM integration points.
    cid = str(uuid4())
    with SessionLocal() as db:
        doc = db.get(Document, world["doc_req_a"])
        db.info["audit_correlation_id"] = cid
        case = ReviewCase(client_id=doc.client_id, document_id=doc.id)
        db.add(case)
        db.flush()
        db.add(ReviewChange(review_case_id=case.id, field_name="tax_id", old_value="PRIVATE_OLD",
                            new_value="PRIVATE_NEW", reason="PRIVATE_REASON", actor="rev-a"))
        db.add(ApprovalRecord(client_id=doc.client_id, document_id=doc.id, decision="approved",
                              actor="rev-a", reason="SECRET_APPROVAL"))
        db.commit()
    rows = events(cid)
    assert {r.action for r in rows} == {"document_reviewed", "document_approved"}
    assert "PRIVATE" not in str([r.after_data for r in rows])
    assert "SECRET" not in str([r.after_data for r in rows])
    aborted = str(uuid4())
    with SessionLocal() as db:
        db.info["audit_correlation_id"] = aborted
        db.add(ApprovalRecord(client_id=world["client"]["A"], document_id=world["doc_req_a"],
                              decision="rejected", actor="rev-a"))
        db.flush()
        db.rollback()
    assert events(aborted) == []


def test_audit_append_only_migration(api, world):
    from importlib import import_module
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    is_postgres = engine.dialect.name == "postgresql"

    if is_postgres:
        module = import_module(
            "migrations.versions.0020_restore_audit_guards"
        )
    else:
        module = import_module(
            "migrations.versions.0010_audit_append_only"
        )

    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()

    for sql in (
        "UPDATE audit_logs SET actor='changed'",
        "DELETE FROM audit_logs",
    ):
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text(sql))

    if is_postgres:
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text("TRUNCATE audit_logs"))
    else:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                module.downgrade()



def test_pdf_decoded_action_and_image_limits():
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject
    from PIL import Image
    writer = PdfWriter()
    page = writer.add_blank_page(100, 100)
    page[NameObject("/AA")] = DictionaryObject({NameObject("/O"): DictionaryObject({
        NameObject("/S"): NameObject("/SubmitForm")})})
    buf = io.BytesIO()
    writer.write(buf)
    assert safety.inspect("action.pdf", buf.getvalue()).reason == "active_content"
    buf = io.BytesIO()
    Image.new("RGB", (5001, 1)).save(buf, format="PNG")
    assert safety.inspect("oversized.png", buf.getvalue()).reason == "image_too_large"


def test_storage_rejects_path_traversal(tmp_path):
    store = LocalWriteOnceStore(str(tmp_path))
    with pytest.raises(StorageIntegrityError):
        store.get("../secrets")
    with pytest.raises(StorageIntegrityError):
        store.put("../other", "a" * 64, b"x")


def test_s3_conditional_version_pinning_and_no_silent_fallback(tmp_path):
    import boto3
    import base64
    from botocore.response import StreamingBody
    from botocore.stub import Stubber
    client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="demo",
                          aws_secret_access_key="demo")
    store = S3WriteOnceStore("evidence", client=client, local=LocalWriteOnceStore(str(tmp_path)))
    data = b"<doc/>"
    digest = hashlib.sha256(data).hexdigest()
    key = f"tenant/{digest}"
    lock = {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled", "Rule": {
        "DefaultRetention": {"Mode": "COMPLIANCE", "Days": 1}}}}
    retention = {"Retention": {"Mode": "COMPLIANCE",
                                "RetainUntilDate": datetime.now(timezone.utc) + timedelta(days=1)}}
    with Stubber(client) as stub:
        stub.add_response("get_object_lock_configuration", lock, {"Bucket": "evidence"})
        stub.add_response("put_object", {"VersionId": "v1"}, {"Bucket": "evidence", "Key": key,
                          "Body": data, "IfNoneMatch": "*", "ChecksumSHA256": base64.b64encode(
                              bytes.fromhex(digest)).decode()})
        stub.add_response("get_object_retention", retention,
                          {"Bucket": "evidence", "Key": key, "VersionId": "v1"})
        ref = store.put("tenant", digest, data)
        assert ref == f"s3:{key}#v1" and store.matches(ref, "tenant", digest)
        stub.add_response("get_object", {"VersionId": "v1", "Body": StreamingBody(io.BytesIO(data), len(data))},
                          {"Bucket": "evidence", "Key": key, "VersionId": "v1"})
        assert store.get(ref) == data
        stub.add_response("get_object_lock_configuration", lock, {"Bucket": "evidence"})
        stub.add_client_error("put_object", service_error_code="PreconditionFailed", http_status_code=412)
        stub.add_response("head_object", {"VersionId": "v1"}, {"Bucket": "evidence", "Key": key})
        stub.add_response("get_object_retention", retention,
                          {"Bucket": "evidence", "Key": key, "VersionId": "v1"})
        with pytest.raises(OriginalExists) as exc:
            store.put("tenant", digest, data)
        assert str(exc.value) == ref
        stub.add_response("get_object_lock_configuration", {"ObjectLockConfiguration": {
            "ObjectLockEnabled": "Enabled"}}, {"Bucket": "evidence"})
        with pytest.raises(StorageIntegrityError):
            store.put("tenant", digest, data)
        stub.assert_no_pending_responses()


def test_revoked_role_loses_new_endpoints(api, world):
    doc = world["doc_req_a"]
    token = bearer("rev-a")
    assert api.get(f"/documents/{doc}/original", headers=token).status_code == 200
    assert api.delete(f"/admin/engagement-roles/{world['grant_id']['rev-a']}", headers=bearer(ADMIN)).status_code == 204
    assert api.get(f"/documents/{doc}/integrity", headers=token).status_code == 404
    assert api.get(f"/documents/{doc}/original", headers=token).status_code == 404
    assert api.get("/documents", headers=token).json() == []


def test_retry_duplicate_and_denied_audit(api, world):
    route = f"/jobs/{world['job_dlq']}/retry"
    first = api.post(route, headers=bearer("mgr-a"))
    second = api.post(route, headers=bearer("mgr-a"))
    assert first.status_code == 201 and second.status_code == 200
    assert any(row.action == "job_retry_requested" and row.after_data["outcome"] == "duplicate"
               for row in events(second.headers["x-correlation-id"]))
    bad = api.post(f"/jobs/{world['job_req_a']}/retry", headers=bearer("mgr-a"))
    assert bad.status_code == 409
    assert any(row.after_data.get("error_code") == "job_not_retryable"
               for row in events(bad.headers["x-correlation-id"]))


def test_worker_input_security_gate_blocks_legacy_unsafe_file(api, world):
    data = b'<!DOCTYPE foo [<!ENTITY x "unsafe">]><foo>&x;</foo>'
    upload_result = upload(api, "req-a", world["batch_a1"], "legacy.xml", b"<foo>safe</foo>")
    doc_id = upload_result.json()["document_id"]
    # Simulate a legacy accepted file, not a tamper; actual hash and reference match.
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.document_id == doc_id))
        sha = hashlib.sha256(data).hexdigest()
        doc.storage_key = main.store.put(doc.client_id, sha, data)
        doc.sha256 = job.input_sha256 = sha
        db.commit()
    called = []
    result = process_one(SessionLocal, main.store, "security-test", processor=lambda *_: called.append(True))
    assert not called
    with SessionLocal() as db:
        job = db.get(ProcessingJob, result)
        assert job.error_code == "unsafe_input" and job.status == "dead_letter"
        cid = job.correlation_id
    assert any(row.action == "input_security_checked" and row.after_data["outcome"] == "failure"
               for row in events(cid))
