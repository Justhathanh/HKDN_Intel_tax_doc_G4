"""Sprint 4: theo dõi chứng từ qua Requester, Reviewer, Manager và Export."""

import hashlib
from pathlib import Path

import pytest

from app import main
from app.db import SessionLocal
from app.domain_models import ExtractionRun, ExtractedField
from app.ocr_handler import is_ocr_available
from app.worker import process_one
from tests.authz_world import INVOICE_1, bearer, build_world, invoice, upload


def process_pending_jobs():
    """Chạy worker thật cho đến khi hết job."""
    while process_one(SessionLocal, main.store, worker_id="qa-review"):
        pass


def api_call(api, user, method, path, status=200, **kwargs):
    response = api.request(
        method,
        path,
        headers=bearer(user),
        **kwargs,
    )
    assert response.status_code == status, response.text
    return response.json()


@pytest.mark.parametrize(
    "returned",
    [False, True],
    ids=["approve", "return-correct-resubmit"],
)
def test_review_to_export(api, returned):
    """E2E XML: Requester -> Reviewer -> Manager -> Export."""
    world = build_world(api)
    batch = world["batch_a1"]
    doc = world["doc_req_a"]

    original = invoice(INVOICE_1)
    process_pending_jobs()

    def call(user, method, path, status=200, **kwargs):
        return api_call(api, user, method, path, status, **kwargs)

    def detail():
        return call("rev-a", "GET", f"/documents/{doc}/review")

    call(
        "req-a",
        "POST",
        f"/batches/{batch}/documents/{doc}/triage",
        json={"decision": "ACCEPT"},
    )

    initial = detail()
    assert initial["review_queue"] in (
        "READY_FOR_REVIEW",
        "NEEDS_CORRECTION",
    )

    field = next(
        item for item in initial["fields"]
        if item["field_name"] == "buyer_name"
    )

    assert field["raw_value"]
    assert field["corrected_value"] is None

    final = field["raw_value"] + " (đã đối chiếu)"
    draft = field["raw_value"] + " (cần kiểm tra)"

    def edit(value):
        call(
            "rev-a",
            "PATCH",
            f"/documents/{doc}/fields/{field['id']}",
            json={
                "value": value,
                "reason": "Đối chiếu với bản gốc",
            },
        )

    def ready():
        state = call(
            "rev-a",
            "POST",
            f"/documents/{doc}/ready-for-review",
            json={
                "reason": "Đã đối chiếu bản gốc và xác nhận dữ liệu",
            },
        )
        assert state["review_queue"] == "READY_FOR_REVIEW"

    def submit():
        state = call(
            "rev-a",
            "POST",
            f"/documents/{doc}/submit-review",
            json={"outcome": "WAITING_MANAGER_APPROVAL"},
        )
        assert state["review_status"] == "WAITING_MANAGER_APPROVAL"

    export = {
        "batch_id": batch,
        "document_ids": [doc],
        "format": "json",
    }

    def assert_export_blocked():
        error = call(
            "req-a",
            "POST",
            "/exports",
            409,
            json=export,
        )
        assert error["error_code"] == "export_not_allowed"

    edit(draft if returned else final)
    ready()
    submit()
    assert_export_blocked()

    if returned:
        decision = call(
            "mgr-a",
            "POST",
            f"/batches/{batch}/return",
            json={
                "document_ids": [doc],
                "to": "reviewer",
                "reason": "Kiểm tra lại nội dung",
            },
        )

        assert decision["returned_to"] == "reviewer"

        reopened = detail()
        assert reopened["review_status"] == "RETURNED"
        assert reopened["review_queue"] == "NEEDS_CORRECTION"

        returned_field = next(
            item for item in reopened["fields"]
            if item["field_name"] == "buyer_name"
        )

        assert returned_field["corrected_value"] == draft
        assert returned_field["raw_value"] == field["raw_value"]

        assert_export_blocked()

        edit(final)
        ready()
        submit()
        assert_export_blocked()

    saved = detail()
    saved_field = next(
        item for item in saved["fields"]
        if item["field_name"] == "buyer_name"
    )

    assert saved_field["raw_value"] == field["raw_value"]
    assert saved_field["effective_value"] == final

    decision = call(
        "mgr-a",
        "POST",
        f"/batches/{batch}/approve",
        json={"document_ids": [doc]},
    )
    assert decision["document_ids"] == [doc]

    job = call(
        "req-a",
        "POST",
        "/exports",
        201,
        json=export,
    )

    download = f"/exports/{job['id']}/download"

    admin_data = call("admin-1", "GET", download)
    assert admin_data["manifest"]["document_ids"] == [doc]

    data = call("req-a", "GET", download)

    assert data["manifest"]["document_ids"] == [doc]

    record, = data["documents"]

    assert record["approval_status"] == "APPROVED"
    assert "buyer_name" in record["corrected_fields"]
    assert record["fields"]["buyer_name"] == final
    assert record["file_sha256"] == hashlib.sha256(original).hexdigest()


@pytest.mark.skipif(
    not is_ocr_available(),
    reason="Cần Tesseract để chạy PDF scan",
)
def test_ocr_scan_requires_structured_extraction(api, monkeypatch):
    """OCR scan chỉ trích xuất page_text, chưa đủ điều kiện ACCEPT."""
    world = build_world(api)
    batch = world["batch_a1"]

    monkeypatch.setenv("OCR_ENABLED", "1")

    name = "invoice_scanned_no_text.pdf"
    original = (
        Path(__file__).parent / "fixtures" / "pdf" / name
    ).read_bytes()

    response = upload(api, "req-a", batch, name, original)
    assert response.status_code == 201, response.text

    doc = response.json()["document_id"]

    process_pending_jobs()

    with SessionLocal() as db:
        run = (
            db.query(ExtractionRun)
            .filter(ExtractionRun.document_id == doc)
            .order_by(ExtractionRun.started_at.desc())
            .first()
        )

        assert run is not None
        assert run.status == "needs_review"

        fields = (
            db.query(ExtractedField)
            .filter(ExtractedField.extraction_run_id == run.id)
            .all()
        )

        assert any(
            field.field_name == "page_text"
            and field.raw_value
            for field in fields
        )

        assert not any(
            field.field_name != "page_text"
            for field in fields
        )

    result = api_call(
        api,
        "req-a",
        "POST",
        f"/batches/{batch}/documents/{doc}/triage",
        409,
        json={"decision": "ACCEPT"},
    )

    assert result["error_code"] == "review_blocked"

