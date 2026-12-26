"""Sprint 4: theo dõi cùng một chứng từ qua các vai trò, dùng DB và worker thật."""
import hashlib
from pathlib import Path

import pytest

from app import main
from app.db import SessionLocal
from app.ocr_handler import is_ocr_available
from app.worker import process_one
from tests.authz_world import INVOICE_1, bearer, build_world, invoice, upload


@pytest.mark.parametrize("returned", [False, True], ids=["approve", "return-correct-resubmit"])
@pytest.mark.parametrize("scan", [False, pytest.param(True, marks=pytest.mark.skipif(
    not is_ocr_available(), reason="Cần Tesseract để chạy PDF scan"))], ids=["xml", "ocr"])
def test_review_to_export(api, returned, scan, monkeypatch):
    world = build_world(api)
    batch, doc = world["batch_a1"], world["doc_req_a"]
    original = invoice(INVOICE_1)
    field_name = "buyer_name"
    if scan:
        monkeypatch.setenv("OCR_ENABLED", "1")
        # This E2E covers the successful OCR path; low-confidence handling is tested separately.
        # Fix the threshold so the result does not vary across CI machines.
        monkeypatch.setenv("OCR_LOW_CONFIDENCE_THRESHOLD", "0.0")
        name = "invoice_scanned_no_text.pdf"
        original = (Path(__file__).parent / "fixtures" / "pdf" / name).read_bytes()
        response = upload(api, "req-a", batch, name, original)
        assert response.status_code == 201, response.text
        doc = response.json()["document_id"]
        field_name = "page_text"
    while process_one(SessionLocal, main.store, worker_id="qa-review"):
        pass

    def call(user, method, path, status=200, **kwargs):
        result = api.request(method, path, headers=bearer(user), **kwargs)
        assert result.status_code == status, result.text
        return result.json()

    def detail():
        return call("rev-a", "GET", f"/documents/{doc}/review")

    def review_field(data):
        return next(f for f in data["fields"] if f["field_name"] == field_name)

    def edit(value):
        call("rev-a", "PATCH", f"/documents/{doc}/fields/{field['id']}",
             json={"value": value, "reason": "Đối chiếu với bản gốc"})

    def ready():
        state = call("rev-a", "POST", f"/documents/{doc}/ready-for-review",
                     json={"reason": "Đã đối chiếu lại bản gốc và xác nhận dữ liệu"})
        assert state["review_queue"] == "READY_FOR_REVIEW"

    def submit():
        state = call("rev-a", "POST", f"/documents/{doc}/submit-review",
                     json={"outcome": "WAITING_MANAGER_APPROVAL"})
        assert state["review_status"] == "WAITING_MANAGER_APPROVAL"

    export = {"batch_id": batch, "document_ids": [doc], "format": "json"}

    def blocked():
        error = call("req-a", "POST", "/exports", 409, json=export)
        assert error["error_code"] == "export_not_allowed"

    call("req-a", "POST", f"/batches/{batch}/documents/{doc}/triage", json={"decision": "ACCEPT"})
    initial = detail()
    assert initial["review_queue"] in ("READY_FOR_REVIEW", "NEEDS_CORRECTION")
    field = review_field(initial)
    assert field["raw_value"] and field["corrected_value"] is None
    if scan:
        assert field["extraction_method"] == "ocr"
    final = field["raw_value"] + " (đã đối chiếu)"
    draft = field["raw_value"] + " (cần kiểm tra)"
    edit(draft if returned else final)
    ready()
    submit()
    blocked()
    if returned:
        reason = "Kiểm tra lại nội dung"
        decision = call("mgr-a", "POST", f"/batches/{batch}/return",
                        json={"document_ids": [doc], "to": "reviewer", "reason": reason})
        assert decision["returned_to"] == "reviewer"
        reopened = detail()
        assert reopened["review_status"] == "RETURNED"
        assert reopened["review_queue"] == "NEEDS_CORRECTION"
        assert review_field(reopened)["corrected_value"] == draft
        assert review_field(reopened)["raw_value"] == field["raw_value"]
        blocked()
        edit(final)
        ready()
        submit()
        blocked()

    saved = review_field(detail())
    assert saved["raw_value"] == field["raw_value"]
    assert saved["effective_value"] == final
    decision = call("mgr-a", "POST", f"/batches/{batch}/approve", json={"document_ids": [doc]})
    assert decision["document_ids"] == [doc]
    job = call("req-a", "POST", "/exports", 201, json=export)
    download = f"/exports/{job['id']}/download"
    call("admin-1", "GET", download, 404)
    data = call("req-a", "GET", download)
    assert data["manifest"]["document_ids"] == [doc]
    record, = data["documents"]
    assert record["approval_status"] == "APPROVED"
    assert field_name in record["corrected_fields"]
    assert record["fields"][field_name] == final
    assert record["file_sha256"] == hashlib.sha256(original).hexdigest()
