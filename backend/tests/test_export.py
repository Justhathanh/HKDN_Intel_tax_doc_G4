"""G4T-60: chỉ export hồ sơ Manager đã duyệt, đúng engagement, có manifest/checksum, chống CSV injection, audit."""
import csv
import hashlib
import io
import json

import pytest
from sqlalchemy import select

from app import export_api, main
from app.db import SessionLocal
from app.domain_models import AuditLog, ExportJob
from app.models import Document
from app.worker import process_one
from tests.authz_world import bearer, build_world, clean_copy, upload

INJECTION = "=HYPERLINK(\"http://x\",\"bam\")"


def _accept_for_review(api, document_id: str):
    with SessionLocal() as db:
        doc = db.get(Document, document_id)
        batch_id, requester, decision = doc.batch_id, doc.uploaded_by, doc.triage_decision
    if decision is None:
        triage = api.post(f"/batches/{batch_id}/documents/{document_id}/triage",
                          json={"decision": "ACCEPT"}, headers=bearer(requester))
        assert triage.status_code == 200, triage.text


def _submit(api, document_id: str):
    _accept_for_review(api, document_id)
    r = api.post(f"/documents/{document_id}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                 headers=bearer("rev-a"))
    assert r.status_code == 200, r.text


def _approve(api, batch_id: str, document_ids=None):
    r = api.post(f"/batches/{batch_id}/approve", json={"document_ids": document_ids}, headers=bearer("mgr-a"))
    assert r.status_code == 200, r.text


def _field_id(api, document_id: str, name: str) -> str:
    detail = api.get(f"/documents/{document_id}/review", headers=bearer("rev-a")).json()
    return next(f["id"] for f in detail["fields"] if f["field_name"] == name)


def _audits(entity_id: str, action: str) -> list[AuditLog]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.entity_id == entity_id, AuditLog.action == action)
                               .order_by(AuditLog.created_at)))


@pytest.fixture()
def world(api):
    """Hai hóa đơn sạch đã review (doc_req_a, doc_ok2); Reviewer sửa buyer_name của doc_req_a thành chuỗi dạng
    công thức. doc_req_a2 (INVOICE_3) còn lỗi chặn nên chưa review."""
    w = build_world(api)
    r = upload(api, "req-a2", w["batch_a1"], "hd_0000046.xml", clean_copy("0000046"))
    assert r.status_code == 201, r.text
    w["doc_ok2"] = r.json()["document_id"]
    while process_one(SessionLocal, main.store, worker_id="w-export"):
        pass
    _accept_for_review(api, w["doc_req_a"])
    r = api.patch(f"/documents/{w['doc_req_a']}/fields/{_field_id(api, w['doc_req_a'], 'buyer_name')}",
                  json={"value": INJECTION, "reason": "kiểm tra CSV injection"}, headers=bearer("rev-a"))
    assert r.status_code == 200, r.text
    _submit(api, w["doc_req_a"])
    _submit(api, w["doc_ok2"])
    return w


def _export(api, batch_id, user="req-a", **body):
    return api.post("/exports", json={"batch_id": batch_id, **body}, headers=bearer(user))


def test_unapproved_document_is_rejected_with_audit(api, world):
    r = _export(api, world["batch_a1"], document_ids=[world["doc_req_a"]])
    assert r.status_code == 409 and r.json()["error_code"] == "export_not_allowed"
    audit = _audits(world["batch_a1"], "export_requested")[-1]
    assert audit.after_data["outcome"] == "conflict"
    assert audit.after_data["rejected"] == [{"document_id": world["doc_req_a"],
                                             "reason": "waiting_manager_approval"}]
    with SessionLocal() as db:
        assert db.scalars(select(ExportJob)).first() is None


def test_reviewer_submit_alone_does_not_make_batch_exportable(api, world):
    r = _export(api, world["batch_a1"])
    assert r.status_code == 409 and r.json()["error_code"] == "nothing_to_export"


@pytest.mark.parametrize("user,status", [("rev-a", 403), ("mgr-a-e2", 404), ("mgr-b", 404), ("admin-1", 404)])
def test_only_export_role_in_same_engagement(api, world, user, status):
    _approve(api, world["batch_a1"])
    r = _export(api, world["batch_a1"], user=user)
    assert r.status_code == status, r.text
    if status == 403:
        assert _audits(world["batch_a1"], "export_requested")[-1].after_data["outcome"] == "denied"


def test_whole_batch_csv_export_and_download(api, world):
    _approve(api, world["batch_a1"])
    r = _export(api, world["batch_a1"])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "completed" and body["engagement_id"] == "E1" and body["format"] == "csv"
    # Requester chỉ xuất hồ sơ do chính mình gửi, dù Batch có nhiều Requester cùng tham gia.
    assert set(body["document_ids"]) == {world["doc_req_a"]}
    assert {(e["document_id"], e["reason"]) for e in body["excluded"]} == {
        (world["doc_dlq"], "processing_error")}

    d = api.get(f"/exports/{body['id']}/download", headers=bearer("req-a"))
    assert d.status_code == 200
    assert hashlib.sha256(d.content).hexdigest() == body["checksum"] == d.headers["X-Checksum-SHA256"]
    rows = list(csv.DictReader(io.StringIO(d.content.decode("utf-8-sig"))))
    by_id = {row["document_id"]: row for row in rows}
    assert set(by_id) == set(body["document_ids"])
    row = by_id[world["doc_req_a"]]
    assert row["seller_tax_id"] == "0109988776"  # giữ số 0 đầu
    assert row["buyer_name"] == "'" + INJECTION  # chống CSV injection, dùng giá trị Reviewer sửa
    assert row["approved_by"] == "mgr-a" and row["engagement_id"] == "E1"

    with SessionLocal() as db:
        job = db.get(ExportJob, body["id"])
        assert job.manifest["requested_by"] == "req-a" and job.manifest["batch_id"] == world["batch_a1"]
        assert job.manifest["checksum_sha256"] == body["checksum"]
    assert _audits(body["id"], "export_requested")[-1].after_data["format"] == "csv"
    assert _audits(body["id"], "export_completed")[-1].correlation_id == \
        _audits(body["id"], "export_requested")[-1].correlation_id
    assert _audits(body["id"], "export_downloaded")[-1].actor == "req-a"

    # Requester thứ hai trong cùng Batch chỉ xuất được chứng từ của chính họ.
    other = _export(api, world["batch_a1"], user="req-a2")
    assert other.status_code == 201, other.text
    assert set(other.json()["document_ids"]) == {world["doc_ok2"]}
    assert api.get(f"/exports/{other.json()['id']}", headers=bearer("req-a")).status_code == 404
    assert api.get(f"/exports/{other.json()['id']}/download", headers=bearer("req-a")).status_code == 404
    assert api.get(f"/exports/{other.json()['id']}/download", headers=bearer("req-a2")).status_code == 200

    history_a = api.get(f"/exports?batch_id={world['batch_a1']}", headers=bearer("req-a"))
    history_a2 = api.get(f"/exports?batch_id={world['batch_a1']}", headers=bearer("req-a2"))
    history_manager = api.get(f"/exports?batch_id={world['batch_a1']}", headers=bearer("mgr-a"))
    assert {item["id"] for item in history_a.json()} == {body["id"]}
    assert {item["id"] for item in history_a2.json()} == {other.json()["id"]}
    assert {item["id"] for item in history_manager.json()} == {body["id"], other.json()["id"]}


def test_partial_batch_export_only_approved_documents(api, world):
    _approve(api, world["batch_a1"], [world["doc_req_a"]])
    # ID chứng từ của Requester khác bị che như tài nguyên không tồn tại.
    r = _export(api, world["batch_a1"], document_ids=[world["doc_req_a"], world["doc_ok2"]])
    assert r.status_code == 404 and r.json()["error_code"] == "not_found"
    r = _export(api, world["batch_a1"], document_ids=[world["doc_req_a"]], format="json")
    assert r.status_code == 201, r.text
    data = json.loads(api.get(f"/exports/{r.json()['id']}/download", headers=bearer("req-a")).content)
    assert data["manifest"]["document_ids"] == [world["doc_req_a"]]
    doc = data["documents"][0]
    assert doc["approval_status"] == "APPROVED" and doc["fields"]["seller_tax_id"] == "0109988776"
    assert doc["fields"]["buyer_name"] == INJECTION and doc["corrected_fields"] == ["buyer_name"]
    assert len(doc["file_sha256"]) == 64


def test_document_outside_batch_is_not_found(api, world):
    _approve(api, world["batch_a1"])
    r = _export(api, world["batch_a1"], document_ids=[world["doc_b"]])
    assert r.status_code == 404


def test_other_engagement_cannot_read_or_download(api, world):
    _approve(api, world["batch_a1"])
    export_id = _export(api, world["batch_a1"]).json()["id"]
    assert api.get(f"/exports/{export_id}", headers=bearer("mgr-a")).status_code == 200
    for user in ("mgr-a-e2", "mgr-b", "admin-1"):
        assert api.get(f"/exports/{export_id}/download", headers=bearer(user)).status_code == 404
    assert api.get(f"/exports/{export_id}/download", headers=bearer("rev-a")).status_code == 403


def test_render_failure_is_recorded(api, world, monkeypatch):
    _approve(api, world["batch_a1"])

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(export_api, "render_csv", boom)
    r = _export(api, world["batch_a1"])
    assert r.status_code == 201 and r.json()["status"] == "failed"
    assert _audits(r.json()["id"], "export_failed")[-1].after_data["outcome"] == "failure"
    assert api.get(f"/exports/{r.json()['id']}/download", headers=bearer("req-a")).status_code == 404


def test_safe_cell():
    assert [export_api.safe_cell(v) for v in ("=1+1", "+84", "-5", "@a", "\tx", "0101", None, "ABC")] == \
        ["'=1+1", "'+84", "'-5", "'@a", "'\tx", "0101", "", "ABC"]
def test_google_sheets_mock_export_and_reconciliation(api, world, monkeypatch):
    """Kiểm tra xuất Google Sheets ở chế độ mock: có target_url, reconciliation và không thiếu chứng từ."""
    monkeypatch.setenv("GOOGLE_SHEETS_MOCK", "1")
    _approve(api, world["batch_a1"])

    r = _export(api, world["batch_a1"], format="google_sheets", sheet_name="approved_docs")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "completed"
    assert body["format"] == "google_sheets"
    assert body["target_url"] and "docs.google.com/spreadsheets/d/" in body["target_url"]

    recon = body["reconciliation"]
    assert recon is not None
    assert recon["expected_count"] == len(body["document_ids"])
    assert recon["written_count"] == len(body["document_ids"])
    assert recon["missing"] == []
    assert recon["mismatch"] is False

    assert _audits(body["id"], "export_completed")[-1].after_data["outcome"] == "success"


def test_split_page_text_separates_from_fields():
    """Đảm bảo page_text được tách khỏi dữ liệu trường (fields) khi xuất."""
    sample_rows = [
        {
            "meta": {"document_id": "doc-1"},
            "fields": {
                "invoice_number": "0000123",
                "page_text": "Noi dung trang 1",
                "page_text_2": "Noi dung trang 2",
            },
            "corrected": [],
        }
    ]
    clean_rows, page_text_rows = export_api._split_page_text(sample_rows)
    assert "page_text" not in clean_rows[0]["fields"]
    assert "page_text_2" not in clean_rows[0]["fields"]
    assert clean_rows[0]["fields"]["invoice_number"] == "0000123"
    assert len(page_text_rows) == 2
    assert {p["page_text"] for p in page_text_rows} == {"Noi dung trang 1", "Noi dung trang 2"}


def test_json_export_contains_separate_page_text_section(api, world):
    """Xuất JSON phải có section `page_text` tách riêng ở cấp root."""
    _approve(api, world["batch_a1"], [world["doc_req_a"]])
    r = _export(api, world["batch_a1"], document_ids=[world["doc_req_a"]], format="json")
    assert r.status_code == 201, r.text
    data = json.loads(api.get(f"/exports/{r.json()['id']}/download", headers=bearer("req-a")).content)
    assert "manifest" in data
    assert "documents" in data
    assert "page_text" in data
    assert isinstance(data["page_text"], list)
    