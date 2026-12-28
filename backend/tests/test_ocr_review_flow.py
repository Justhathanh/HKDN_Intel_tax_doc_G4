"""Luồng ảnh / PDF quét: Requester báo sai dữ liệu -> Reviewer xác nhận -> Manager duyệt / trả về -> Export.

Chữ OCR được cấp sẵn qua `ocr_backend` nên chạy được trên máy và CI không cài Tesseract.
"""
from pathlib import Path

import pytest

from app import main
from app.db import SessionLocal
from app.extraction import extract_processor
from app.pdf_text import extract_pdf_text
from app.worker import process_one
from tests.authz_world import GROUND_TRUTH, bearer, build_world, upload

FIXTURES = Path(__file__).parent / "fixtures"
PDF = "invoice_digital_text_layer.pdf"
TEXT = "\n".join(p.text for p in extract_pdf_text((FIXTURES / GROUND_TRUTH[PDF]["relative_path"]).read_bytes()).pages)
IMAGE, SCANNED_PDF = "invoice_scan_clean.png", "invoice_scanned_no_text.pdf"
TOTAL = "Tổng cộng tiền thanh toán: 55.000.000 VND"


def _run_jobs(text=TEXT, confidence=0.93):
    def processor(job, data):
        return extract_processor(job, data, ocr_backend=lambda _img: (text, confidence))
    while process_one(SessionLocal, main.store, worker_id="ocr-flow", processor=processor):
        pass


def _call(api, user, method, path, status=200, **kwargs):
    r = api.request(method, path, headers=bearer(user), **kwargs)
    assert r.status_code == status, r.text
    return r.json()


def _batch(api):
    """Lô của một khách hàng có MST trùng bên mua trên hóa đơn mẫu, để qua kiểm tra pháp nhân."""
    build_world(api)
    while process_one(SessionLocal, main.store, worker_id="seed"):
        pass
    tax_id = GROUND_TRUTH[PDF]["fields"]["buyer_tax_id"]
    client = _call(api, "admin-1", "POST", "/clients", 201, json={"name": "KH quét", "tax_id": tax_id})["id"]
    _call(api, "admin-1", "POST", "/admin/engagements", 201, json={"client_id": client, "code": "E1"})
    for user, role in (("req-a", "requester"), ("rev-a", "reviewer"), ("mgr-a", "engagement_manager")):
        _call(api, "admin-1", "POST", "/admin/engagement-roles", 201,
              json={"user_id": user, "client_id": client, "engagement_id": "E1", "role": role})
    return _call(api, "req-a", "POST", "/batches", 201, json={"client_id": client, "engagement_id": "E1"})["id"]


def _flagged_scan(api, name=IMAGE, **ocr):
    """Tải ảnh / PDF quét lên và Requester báo sai dữ liệu, đúng luồng khi OCR còn trường cần xem lại."""
    batch = _batch(api)
    doc = upload(api, "req-a", batch, name, (FIXTURES / GROUND_TRUTH[name]["relative_path"]).read_bytes()).json()["document_id"]
    _run_jobs(**ocr)
    path = f"/batches/{batch}/documents/{doc}/triage"
    # Còn trường cần xem lại thì chưa được tiếp nhận thẳng.
    assert _call(api, "req-a", "POST", path, 409, json={"decision": "ACCEPT"})["error_code"] == "review_blocked"
    _call(api, "req-a", "POST", path, json={
        "decision": "INVALID", "field_issues": [{"field_name": "gross_total", "reason": "Chữ quét mờ"}]})
    return batch, doc


def _review(api, doc):
    return _call(api, "rev-a", "GET", f"/documents/{doc}/review")


def _confirm(api, doc, values=None, skip=()):
    """Reviewer đối chiếu bản gốc: giữ giá trị đọc đúng, thay giá trị trong `values`."""
    body = _review(api, doc)
    for field in body["fields"]:
        name = field["field_name"]
        value = (values or {}).get(name, field["effective_value"])
        if name == "page_text" or name in skip or value is None or field["corrected_value"] == value:
            continue
        body = _call(api, "rev-a", "PATCH", f"/documents/{doc}/fields/{field['id']}",
                     json={"value": value, "reason": "Đã đối chiếu bản gốc"})
    return body


def _submit(api, doc):
    _call(api, "rev-a", "POST", f"/documents/{doc}/ready-for-review", json={"reason": "Đã đối chiếu"})
    return _call(api, "rev-a", "POST", f"/documents/{doc}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"})


@pytest.mark.parametrize("name", [IMAGE, SCANNED_PDF], ids=["image", "pdf"])
@pytest.mark.parametrize("returned", [False, True], ids=["approve", "return-correct-resubmit"])
def test_scan_review_to_export(api, returned, name):
    batch, doc = _flagged_scan(api, name)
    body = _confirm(api, doc)
    assert (body["blocking"], body["warnings"]) == ([], [])
    assert _submit(api, doc)["review_status"] == "WAITING_MANAGER_APPROVAL"
    if returned:
        _call(api, "mgr-a", "POST", f"/batches/{batch}/return",
              json={"document_ids": [doc], "to": "reviewer", "reason": "Kiểm tra lại tên bên bán"})
        assert _review(api, doc)["review_status"] == "RETURNED"
        _confirm(api, doc, {"seller_name": "CÔNG TY ĐÃ ĐỐI CHIẾU"})
        _submit(api, doc)
    _call(api, "mgr-a", "POST", f"/batches/{batch}/approve", json={"document_ids": [doc]})
    export = _call(api, "req-a", "POST", "/exports", 201,
                   json={"batch_id": batch, "document_ids": [doc], "format": "json"})
    record, = _call(api, "req-a", "GET", f"/exports/{export['id']}/download")["documents"]
    assert record["fields"]["gross_total"]


def test_unconfirmed_field_still_blocks(api):
    _, doc = _flagged_scan(api)
    body = _confirm(api, doc, skip={"invoice_number"})
    assert "ocr_field_confidence_thresholds" in body["blocking"]
    _call(api, "rev-a", "POST", f"/documents/{doc}/ready-for-review", 409, json={"reason": "Bỏ sót một trường"})


def test_wrong_total_blocks_until_corrected(api):
    assert TOTAL in TEXT
    _, doc = _flagged_scan(api, text=TEXT.replace(TOTAL, TOTAL.replace("55.000.000", "56.000.000")))
    assert _confirm(api, doc)["blocking"] == ["totals_consistent"]
    assert _confirm(api, doc, {"gross_total": "55000000"})["blocking"] == []
    assert _confirm(api, doc, {"gross_total": "57000000"})["blocking"] == ["totals_consistent"]


def test_removing_a_correction_blocks_again(api):
    _, doc = _flagged_scan(api)
    body = _confirm(api, doc)
    field = next(f for f in body["fields"] if f["field_name"] == "invoice_number")
    body = _call(api, "rev-a", "PATCH", f"/documents/{doc}/fields/{field['id']}",
                 json={"value": None, "reason": "Bỏ xác nhận"})
    assert "ocr_field_confidence_thresholds" in body["blocking"]
