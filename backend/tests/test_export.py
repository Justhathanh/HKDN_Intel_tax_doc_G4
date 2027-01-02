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


@pytest.mark.parametrize("user,status", [("rev-a", 403), ("mgr-a-e2", 404), ("mgr-b", 404)])
def test_only_export_role_in_same_engagement(api, world, user, status):
    _approve(api, world["batch_a1"])
    r = _export(api, world["batch_a1"], user=user)
    assert r.status_code == status, r.text
    if status == 403:
        assert _audits(world["batch_a1"], "export_requested")[-1].after_data["outcome"] == "denied"


def test_administrator_can_export_any_engagement(api, world):
    _approve(api, world["batch_a1"])
    response = _export(api, world["batch_a1"], user="admin-1")
    assert response.status_code == 201, response.text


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
    for user in ("mgr-a-e2", "mgr-b"):
        assert api.get(f"/exports/{export_id}/download", headers=bearer(user)).status_code == 404
    assert api.get(f"/exports/{export_id}/download", headers=bearer("admin-1")).status_code == 200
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
    assert body["target_url"] is None and body["mode"] == "mock" and body["spreadsheet_id"]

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


def test_sheet_append_is_scoped_and_idempotent(api, world, monkeypatch):
    monkeypatch.setenv("GOOGLE_SHEETS_MOCK", "1")
    _approve(api, world["batch_a1"])
    first = _export(api, world["batch_a1"], format="google_sheets").json()
    assert first["status"] == "completed", first
    target = first["spreadsheet_id"]
    appended = _export(api, world["batch_a1"], format="google_sheets", spreadsheet_id=target)
    assert appended.status_code == 201
    result = appended.json()
    assert result["status"] == "completed" and result["reconciliation"]["already_present"] == [world["doc_req_a"]]
    assert not result["reconciliation"]["mismatch"]
    assert _export(api, world["batch_a1"], user="req-a2", format="google_sheets", spreadsheet_id=target).status_code == 404
    assert _export(api, world["batch_a1"], format="google_sheets", spreadsheet_id="arbitrary-external-sheet").status_code == 404
    assert _export(api, world["batch_a1"], format="google_sheets", spreadsheet_id=target, sheet_name="other").status_code == 404
    assert _export(api, world["batch_a1"], format="google_sheets", sheet_name="page_text").status_code == 422


def test_sheets_missing_config_fails_without_fake_success(api, world, monkeypatch):
    monkeypatch.delenv("GOOGLE_SHEETS_MOCK", raising=False)
    monkeypatch.delenv("GOOGLE_SHEETS_CREDENTIALS_JSON", raising=False)
    monkeypatch.delenv("GOOGLE_SHEETS_CREDENTIALS_FILE", raising=False)
    _approve(api, world["batch_a1"])
    result = _export(api, world["batch_a1"], format="google_sheets").json()
    assert result["status"] == "failed" and result["error_message"] == "google_sheets_not_configured"
    assert not result["target_url"]


def test_page_text_preserves_each_source_page(monkeypatch):
    from types import SimpleNamespace as NS
    fields = [NS(field_name="page_text", corrected_value=None, normalized_value=None, raw_value="page one", source_anchor={"page_number": 1}),
              NS(field_name="page_text", corrected_value=None, normalized_value=None, raw_value="page two", source_anchor={"page_number": 2})]
    monkeypatch.setattr(export_api.review, "latest_run", lambda *args: NS(id="run"))
    monkeypatch.setattr(export_api.review, "run_fields", lambda *args: fields)
    monkeypatch.setattr(export_api, "_approval", lambda *args: None)
    names, rows = export_api._rows(None, NS(id="batch", engagement_id="engagement"), [NS(id="doc", original_name="multi.pdf", sha256="hash")])
    clean, pages = export_api._split_page_text(rows)
    assert names == [] and clean[0]["fields"] == {}
    assert [(p["page_number"], p["page_text"]) for p in pages] == [("1", "page one"), ("2", "page two")]


def test_sheet_adapter_append_different_fields_and_preserve_pages(monkeypatch):
    from app import google_sheets as gs
    monkeypatch.setenv("GOOGLE_SHEETS_MOCK", "1")
    def row(doc, fields): return {"meta": {"document_id": doc}, "fields": fields}
    def page(doc, text): return {"document_id": doc, "page_number": "1", "page_text": text}
    args = {"title": "test", "meta_columns": ("document_id",), "field_names": ["gross_total", "invoice_number"]}
    first = gs.export_to_google_sheets(**args, rows=[row("A", {"gross_total": "10.01", "invoice_number": "0001"})], page_text_rows=[page("A", "page A")])
    target = first["spreadsheet_id"]
    second = gs.export_to_google_sheets(**{**args, "field_names": ["buyer_name", "gross_total", "invoice_number"]},
        spreadsheet_id=target, rows=[row("B", {"gross_total": "20.02", "invoice_number": "0002", "buyer_name": "Buyer"})],
        page_text_rows=[page("B", "page B")])
    assert not second["reconciliation"]["mismatch"]
    main = gs._read_tab(None, target, gs.DEFAULT_DATA_TAB)
    assert main[0] == ["document_id", "_idempotency_key", "gross_total", "invoice_number", "buyer_name"]
    assert main[1][:4] == ["A", "A", "10.01", "0001"] and main[2] == ["B", "B", "20.02", "0002", "Buyer"]
    pages = gs._read_tab(None, target, gs.DEFAULT_PAGE_TEXT_TAB)
    assert [r[3] for r in pages[1:]] == ["page A", "page B"]
    again = gs.export_to_google_sheets(**args, spreadsheet_id=target, rows=[row("A", {"gross_total": "10.01", "invoice_number": "0001"})], page_text_rows=[page("A", "page A")])
    assert again["reconciliation"]["already_present"] == ["A"] and not again["reconciliation"]["mismatch"]
    assert len(gs._read_tab(None, target, gs.DEFAULT_DATA_TAB)) == 3
    assert len(gs._read_tab(None, target, gs.DEFAULT_PAGE_TEXT_TAB)) == 3


def test_sheet_live_adapter_link_and_individual_access_without_network(monkeypatch):
    from app import google_sheets as gs
    monkeypatch.delenv("GOOGLE_SHEETS_MOCK", raising=False)
    monkeypatch.setenv("GOOGLE_SHEETS_USER_EMAILS_JSON", '{"req-a":"requester@example.invalid"}')
    writes = []
    class Request:
        def __init__(self, response): self.response = response
        def execute(self): return self.response
    class Sheets:
        def spreadsheets(self): return self
        def create(self, **kwargs): return Request({"spreadsheetId": "fake-provider-test-id"})
    class Drive:
        def permissions(self): return self
        def create(self, **kwargs): writes.append(kwargs); return Request({"id": "permission-id"})
    original_read, original_write = gs._read_tab, gs._write_rows
    monkeypatch.setattr(gs, "_load_service", lambda: (Sheets(), Drive()))
    monkeypatch.setattr(gs, "_read_tab", lambda service, *args: original_read(None, *args))
    monkeypatch.setattr(gs, "_write_rows", lambda service, *args: original_write(None, *args))
    result = gs.export_to_google_sheets(title="synthetic", meta_columns=("document_id",), field_names=["gross_total"],
        rows=[{"meta":{"document_id":"doc"}, "fields":{"gross_total":"123.45"}}], page_text_rows=[], user_id="req-a")
    assert result["mode"] == "live" and result["spreadsheet_url"].endswith("/fake-provider-test-id")
    assert result["reconciliation"]["written_total_amount"] == "123.45"
    assert writes == [{"fileId":"fake-provider-test-id", "body":{"type":"user", "role":"writer", "emailAddress":"requester@example.invalid"}, "sendNotificationEmail": False}]
    with pytest.raises(export_api.ApiError, match="google_sheets_not_configured"):
        gs.export_to_google_sheets(title="synthetic", meta_columns=("document_id",), field_names=[], rows=[], page_text_rows=[], user_id="other")


def test_sheet_resize_and_raw_update_for_wide_or_long_exports():
    from app import google_sheets as gs
    operations = []
    class Request:
        def __init__(self, value): self.value = value
        def execute(self): return self.value
    class Service:
        def spreadsheets(self): return self
        def values(self): return self
        def get(self, **kwargs): return Request({"sheets": [{"properties": {"title":"tax data", "sheetId":7,
            "gridProperties":{"rowCount":1000, "columnCount":26}}}]})
        def batchUpdate(self, **kwargs): operations.append(kwargs["body"]); return Request({})
        def update(self, **kwargs): operations.append(kwargs); return Request({})
    gs._write_rows(Service(), "fake-target", "tax data", 1001, [["=formula"] * 42])
    grid = operations[0]["requests"][0]["updateSheetProperties"]["properties"]["gridProperties"]
    assert grid == {"rowCount":1001, "columnCount":42}
    assert operations[1]["range"] == "'tax data'!A1001" and operations[1]["valueInputOption"] == "RAW"
    assert operations[1]["body"]["values"][0][0] == "=formula"



def test_oauth_export_requires_link_and_binds_append_to_google_identity(api, world, monkeypatch):
    from app import google_oauth
    from app.models import GoogleSheetsConnection
    from cryptography.fernet import Fernet
    monkeypatch.delenv("GOOGLE_SHEETS_MOCK", raising=False)
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("GOOGLE_OAUTH_ENCRYPTION_KEY", Fernet.generate_key().decode())
    _approve(api, world["batch_a1"])
    missing = _export(api, world["batch_a1"], format="google_sheets").json()
    assert missing["status"] == "failed" and missing["error_message"] == "google_oauth_not_linked"
    with SessionLocal() as db:
        db.add(GoogleSheetsConnection(user_id="req-a", google_sub="google-a", email="a@example.test", encrypted_refresh="test"))
        db.commit()
    sentinel = object()
    calls = []
    monkeypatch.setattr(google_oauth, "credentials_for", lambda *args: sentinel)
    def fake_provider(**kwargs):
        assert kwargs["oauth_credentials"] is sentinel
        calls.append(kwargs)
        return {"spreadsheet_id": "provider-test", "spreadsheet_url": "https://docs.google.com/spreadsheets/d/provider-test",
                "sheet_name": kwargs["sheet_name"], "page_text_tab": "page_text", "mode": "live",
                "reconciliation": {"mismatch": False}}
    monkeypatch.setattr(export_api, "export_to_google_sheets", fake_provider)
    first = _export(api, world["batch_a1"], format="google_sheets").json()
    assert first["status"] == "completed" and first["target_url"]
    with SessionLocal() as db:
        assert db.get(ExportJob, first["id"]).manifest["google_subject"] == "google-a"
    assert _export(api, world["batch_a1"], format="google_sheets", spreadsheet_id="provider-test").json()["status"] == "completed"
    assert _export(api, world["batch_a1"], user="req-a2", format="google_sheets", spreadsheet_id="provider-test").status_code == 404
    with SessionLocal() as db:
        db.get(GoogleSheetsConnection, "req-a").google_sub = "different-account"
        db.commit()
    assert _export(api, world["batch_a1"], format="google_sheets", spreadsheet_id="provider-test").status_code == 404
    assert len(calls) == 2
