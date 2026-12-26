"""G4T-57 / ST11. Ground truth G4T-42, phân loại văn bản và kiểm tra API sau worker."""
import json
from pathlib import Path

import pytest
from pypdf import PdfReader

from app import main
from app.classification import classify_text
from app.db import SessionLocal
from app.ocr_handler import is_ocr_available, run_ocr_on_image_bytes
from app.states import State
from app.worker import process_one
from tests.test_e2e_pipeline import _create_client_and_batch, _upload_file

ROOT = Path(__file__).parent / "fixtures"
TRUTH = json.loads((ROOT / "ground_truth.json").read_text(encoding="utf-8"))["files"]


def check(result, label, allowed):
    assert result.document_type.value == label
    assert result.classification_status.value == ("classified" if allowed else "needs_review")
    assert result.allow_extraction is allowed
    assert result.target_state == State.NEEDS_REVIEW
    assert 0 <= result.confidence <= 1 and result.reason.strip()


@pytest.mark.parametrize("name", [
    "invoice_digital_text_layer.pdf", "tax_notice_cqt.pdf", "tax_payment_receipt_nsnn.pdf",
    "non_tax_contract.pdf", "mixed_documents_multi_page.pdf",
])
def test_pdf_ground_truth(name):
    meta = TRUTH[name]
    pages = PdfReader(ROOT / meta["relative_path"]).pages
    text = "\n".join(page.extract_text() or "" for page in pages)
    assert text.strip()
    label = meta["expected_document_type"]
    check(classify_text(text), label, label not in {"UNKNOWN", "MIXED"})


@pytest.mark.parametrize("text", [None, "  \n", "Mã số 123 - ngày 01/01/2026", "### ???"])
def test_insufficient_evidence(text):
    check(classify_text(text), "UNKNOWN", False)


@pytest.mark.parametrize("threshold, allowed", [(0.69, True), (0.70, True), (0.71, False)])
def test_confidence_boundary(threshold, allowed):
    result = classify_text("INVOICE", min_confidence=threshold)
    assert result.confidence == pytest.approx(0.7)
    check(result, "INVOICE", allowed)


@pytest.mark.skipif(not is_ocr_available(), reason="Cần Tesseract")
@pytest.mark.parametrize("name", ["invoice_scan_clean.png", "invoice_scan_blurred.png"])
def test_scan_ocr(name):
    meta = TRUTH[name]
    page = run_ocr_on_image_bytes((ROOT / meta["relative_path"]).read_bytes())
    result = classify_text(page.text)
    if meta.get("quality") == "blurred" and result.document_type.value == "UNKNOWN":
        check(result, "UNKNOWN", False)
    else:
        check(result, meta["expected_document_type"], True)


def processed(api, name):
    meta = TRUTH[name]
    _, batch, headers = _create_client_and_batch(api)
    upload = _upload_file(api, batch, headers, name, (ROOT / meta["relative_path"]).read_bytes())
    assert upload.status_code == 201, upload.text
    doc = upload.json()["document_id"]
    job = process_one(SessionLocal, main.store, worker_id="qa-57")
    assert job
    path = f"/documents/{doc}"
    response = api.get(path, headers=headers)
    assert response.status_code == 200, response.text
    document = response.json()
    jobs = api.get(path + "/jobs", headers=headers).json()["latest"]
    assert jobs["job_id"] == job and jobs["status"] == "succeeded"
    assert document["status"] != "approved"
    extraction = api.get(path + "/extraction", headers=headers)
    assert extraction.status_code == 200, extraction.text
    data = extraction.json()
    assert data["document_id"] == doc
    return document, data, job


@pytest.mark.parametrize("name", ["non_tax_contract.pdf", "mixed_documents_multi_page.pdf"])
def test_unconfirmed_pdf_has_no_business_fields(api, name):
    _, data, _ = processed(api, name)
    extracted = [f["field_name"] for f in data["fields"]
                 if f["field_name"] != "page_text" and f["field_status"] != "missing"]
    assert not extracted, f"Unexpected business fields: {extracted}"


@pytest.mark.parametrize("name", ["invoice_digital_text_layer.pdf", "non_tax_contract.pdf",
                                  "mixed_documents_multi_page.pdf"])
def test_worker_classification_api(api, name):
    document, data, job = processed(api, name)
    meta = TRUTH[name]
    metadata = (data.get("run") or {}).get("metadata") or {}
    result = document.get("classification") or data.get("classification") or metadata.get("classification")
    assert result, "G4T-57: missing classification after worker"
    assert result.get("processing_job_id", (data.get("run") or {}).get("job_id")) == job
    label = meta["expected_document_type"]
    allowed = label not in {"UNKNOWN", "MIXED"}
    assert result["document_type"] == label
    assert result["classification_status"] == ("classified" if allowed else "needs_review")
    assert result["allow_extraction"] is allowed
    assert result["target_state"] == "needs_review"
    assert 0 <= result["confidence"] <= 1 and result["reason"].strip()
