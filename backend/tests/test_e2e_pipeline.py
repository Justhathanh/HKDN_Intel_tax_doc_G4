"""Kiểm thử tích hợp End-to-End xuyên suốt từ Upload đến Kết quả xử lý (G4T-92).

Mục tiêu: Kiểm chứng luồng nghiệp vụ xuyên suốt thật (không dùng mock) từ:
  Tạo Client/Batch -> Upload API -> Tạo ProcessingJob -> Worker thực thi ->
  Lưu ExtractionRun / ExtractedField / DocumentValidation -> Truy xuất qua API contract.

Bao phủ:
- XML hóa đơn chuẩn (`tct_hdon_01_vat10_standard.xml`) -> SUCCEEDED + trích xuất trường + validation.
- PDF điện tử có text-layer (`invoice_digital_text_layer.pdf`) -> SUCCEEDED + `page_text` (`pdf_text`).
- PDF scan không có text-layer (`invoice_scanned_no_text.pdf`) -> đánh dấu `needs_ocr` khi tắt OCR.
- Ảnh scan (`invoice_scan_clean.png`) -> trả về `unsupported_document` khi tắt OCR (`OCR_ENABLED=0`), không báo thành công giả.
- Negative cases: file hỏng/XML lỗi cú pháp, OCR failure (retry -> DLQ), unauthorized & cross-tenant access.
"""
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs, main
from app.db import SessionLocal
from app.domain_models import DocumentValidation, ExtractedField, ExtractionRun
from app.jobs import JobStatus
from app.models import Document, ProcessingJob
from app.worker import process_one

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
TEST_FILES_DIR = Path(__file__).resolve().parents[2] / "docs" / "test" / "files"
GROUND_TRUTH = json.loads((FIXTURES_DIR / "ground_truth.json").read_text(encoding="utf-8"))
CLIENT_A_TAX_ID = GROUND_TRUTH["default_client_tax_id"]
CLIENT_B_TAX_ID = GROUND_TRUTH["files"]["tct_hdon_02_vat8_multi_rate.xml"]["client_tax_id"]


def _create_client_and_batch(api, name="Cty E2E THTax", tax_id="0108877665", engagement="ENG-E2E-2026"):
    """Tạo client và batch qua API chuẩn FE-compatible."""
    base_headers = {"X-User": "qa_e2e_user"}
    c_res = api.post("/clients", json={"name": name, "tax_id": tax_id}, headers=base_headers)
    assert c_res.status_code == 201, c_res.text
    client_id = c_res.json()["id"]

    auth_headers = {"X-User": "qa_e2e_user", "X-Client-Ids": client_id}
    b_res = api.post(
        "/batches",
        json={"client_id": client_id, "engagement_id": engagement},
        headers=auth_headers,
    )
    assert b_res.status_code == 201, b_res.text
    batch_id = b_res.json()["id"]
    return client_id, batch_id, auth_headers


def _upload_file(api, batch_id, headers, filename, data: bytes):
    return api.post(
        f"/batches/{batch_id}/documents",
        files={"file": (filename, data)},
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
    )


# ==============================================================================
# 1. HAPPY PATHS: XML, PDF TEXT-LAYER, PDF SCAN (NEEDS_OCR)
# ==============================================================================

def test_e2e_xml_upload_worker_extraction_and_api_retrieval(api):
    """E2E 1: Upload XML hóa đơn -> Job queued -> Worker parse XML thật -> Persist DB -> Đọc qua API."""
    xml_bytes = (FIXTURES_DIR / "xml" / "tct_hdon_01_vat10_standard.xml").read_bytes()
    _, batch_id, headers = _create_client_and_batch(api, tax_id="0108877665")

    up_res = _upload_file(api, batch_id, headers, "hoadon_01.xml", xml_bytes)
    assert up_res.status_code == 201
    doc_id = up_res.json()["document_id"]

    # Xác nhận job đã được tạo ở trạng thái queued
    jobs_before = api.get(f"/documents/{doc_id}/jobs", headers=headers)
    assert jobs_before.status_code == 200
    assert jobs_before.json()["latest"]["status"] == "queued"
    job_id = jobs_before.json()["latest"]["job_id"]

    # Worker thật xử lý job (không mock)
    processed_id = process_one(SessionLocal, main.store, worker_id="e2e-worker-xml")
    assert processed_id == job_id

    # Kiểm tra kết quả qua API contract
    job_res = api.get(f"/jobs/{job_id}", headers=headers)
    assert job_res.status_code == 200
    job_body = job_res.json()
    assert job_body["status"] == "succeeded"
    assert job_body["display_status"] == "SUCCEEDED"
    assert job_body["processor_version"].startswith("xml-parser")

    # Kiểm tra dữ liệu đã persist xuống ExtractionRun, ExtractedField & DocumentValidation
    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.job_id == job_id))
        assert run is not None
        assert run.status == "succeeded"
        assert run.document_id == doc_id

        fields = {
            f.field_name: f
            for f in db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id))
        }
        assert fields["invoice_number"].normalized_value == "0000045"
        assert fields["seller_tax_id"].normalized_value == "0109988776"
        assert fields["gross_total"].normalized_value == "49500000"
        assert fields["direction"].normalized_value == "incoming"

        validations = {
            v.rule_code: v
            for v in db.scalars(select(DocumentValidation).where(DocumentValidation.document_id == doc_id))
        }
        assert validations["totals_consistent"].status == "passed"
        assert validations["required_fields_present"].status == "passed"


def test_e2e_digital_pdf_text_layer_extraction(api):
    """E2E 2: Upload PDF điện tử có text-layer -> Worker trích xuất từng trang -> Persist DB & API."""
    pdf_bytes = (FIXTURES_DIR / "pdf" / "invoice_digital_text_layer.pdf").read_bytes()
    _, batch_id, headers = _create_client_and_batch(api, tax_id="0317654321")

    up_res = _upload_file(api, batch_id, headers, "invoice_digital.pdf", pdf_bytes)
    assert up_res.status_code == 201
    doc_id = up_res.json()["document_id"]

    job_id = process_one(SessionLocal, main.store, worker_id="e2e-worker-pdf")
    assert job_id is not None

    job_res = api.get(f"/jobs/{job_id}", headers=headers)
    assert job_res.status_code == 200
    assert job_res.json()["status"] == "succeeded"
    assert job_res.json()["processor_version"].startswith("pdf-text-layer")

    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.job_id == job_id))
        assert run.status == "succeeded"
        assert run.metadata_json["outcome"] == "parsed"

        all_pdf_fields = list(db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id)))
        page_fields = [f for f in all_pdf_fields if f.field_name == "page_text"]
        assert len(page_fields) == 1
        assert page_fields[0].field_name == "page_text"
        assert page_fields[0].extraction_method == "pdf_text"
        assert page_fields[0].field_status == "present"
        assert page_fields[0].source_anchor["needs_ocr"] is False

        rule = db.scalar(
            select(DocumentValidation).where(
                DocumentValidation.document_id == doc_id,
                DocumentValidation.rule_code == "pdf_text_layer_available",
            )
        )
        assert rule.status == "passed"


def test_e2e_scanned_pdf_routes_to_needs_ocr(api, monkeypatch):
    """E2E 3: Upload PDF scan không có text-layer -> Worker đánh dấu needs_ocr khi tắt OCR (OCR_ENABLED=0)."""
    monkeypatch.setenv("OCR_ENABLED", "0")
    scan_pdf = (FIXTURES_DIR / "pdf" / "invoice_scanned_no_text.pdf").read_bytes()
    _, batch_id, headers = _create_client_and_batch(api, tax_id="0108877665")

    up_res = _upload_file(api, batch_id, headers, "invoice_scan.pdf", scan_pdf)
    assert up_res.status_code == 201
    doc_id = up_res.json()["document_id"]

    job_id = process_one(SessionLocal, main.store, worker_id="e2e-worker-scan")
    assert job_id is not None

    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.job_id == job_id))
        assert run.status == "needs_ocr"
        assert run.metadata_json["outcome"] == "needs_ocr"
        assert run.metadata_json["ocr_pages"] == [1]

        page = db.scalar(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id))
        assert page.field_status == "missing"
        assert page.normalized_value is None
        assert page.source_anchor["needs_ocr"] is True

        rule = db.scalar(
            select(DocumentValidation).where(
                DocumentValidation.document_id == doc_id,
                DocumentValidation.rule_code == "pdf_text_layer_available",
            )
        )
        assert rule.status == "failed"


def test_e2e_image_ocr_unsupported_when_ocr_disabled(api, monkeypatch):
    """E2E 4 (Case tắt OCR): Ảnh PNG/JPG trả về unsupported_document khi OCR_ENABLED=0, không báo thành công giả."""
    monkeypatch.setenv("OCR_ENABLED", "0")
    png_bytes = (FIXTURES_DIR / "images" / "invoice_scan_clean.png").read_bytes()
    _, batch_id, headers = _create_client_and_batch(api, tax_id="0108877665")

    up_res = _upload_file(api, batch_id, headers, "invoice_scan.png", png_bytes)
    assert up_res.status_code == 201
    doc_id = up_res.json()["document_id"]

    job_id = process_one(SessionLocal, main.store, worker_id="e2e-worker-img")
    assert job_id is not None

    job_res = api.get(f"/jobs/{job_id}", headers=headers)
    assert job_res.status_code == 200
    body = job_res.json()
    assert body["status"] == "dead_letter"
    assert body["display_status"] == "FAILED"
    assert body["error"]["code"] == "unsupported_document"


# ==============================================================================
# 2. NEGATIVE CASES: FILE LỖI, OCR FAILURE, UNAUTHORIZED / CROSS-TENANT
# ==============================================================================

def test_e2e_negative_corrupt_and_malformed_files(api):
    """Negative 1: PDF hỏng bị chặn ngay ở Upload; XML sai cú pháp bị Worker đẩy vào dead_letter."""
    _, batch_id, headers = _create_client_and_batch(api, tax_id="0108877665")

    # 1. PDF hỏng -> Upload từ chối 422, không tạo job
    corrupt_pdf = (TEST_FILES_DIR / "corrupt_invoice.pdf").read_bytes()
    res_pdf = _upload_file(api, batch_id, headers, "corrupt.pdf", corrupt_pdf)
    assert res_pdf.status_code == 422
    assert res_pdf.json()["error_code"] == "corrupt_file"
    bad_doc_id = res_pdf.json().get("document_id")
    if bad_doc_id is not None:
        assert api.get(f"/documents/{bad_doc_id}/jobs", headers=headers).json()["items"] == []
    with SessionLocal() as db:
        assert db.scalars(select(ProcessingJob)).all() == []

    # 2. XML lỗi cú pháp -> Upload cũng chặn ngay 422 corrupt_file, không tạo job rác
    malformed_xml = (FIXTURES_DIR / "xml" / "malformed_invoice.xml").read_bytes()
    res_malformed = _upload_file(api, batch_id, headers, "malformed.xml", malformed_xml)
    assert res_malformed.status_code == 422
    assert res_malformed.json()["error_code"] == "corrupt_file"

    # 3. XML đúng cú pháp nhưng sai cấu trúc hóa đơn -> Upload 201 -> Worker đẩy vào dead_letter (xml_schema_invalid)
    bad_schema_xml = b'<?xml version="1.0" encoding="UTF-8"?><HDon><DLHDon><TTChung/></DLHDon></HDon>'
    res_xml = _upload_file(api, batch_id, headers, "bad_schema.xml", bad_schema_xml)
    assert res_xml.status_code == 201
    xml_doc_id = res_xml.json()["document_id"]

    job_id = process_one(SessionLocal, main.store, worker_id="e2e-worker-neg")
    job_body = api.get(f"/jobs/{job_id}", headers=headers).json()
    assert job_body["status"] == "dead_letter"
    assert job_body["error"]["code"] == "xml_schema_invalid"

    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.job_id == job_id))
        assert run.status == "failed"
        assert run.error_code == "xml_schema_invalid"
        assert run.document_id == xml_doc_id


def test_e2e_negative_ocr_failure_retry_and_dead_letter(api):
    """Negative 2: Lỗi OCR tạm thời (ocr_timeout) retry theo backoff; quá ngưỡng max_attempts -> DLQ."""
    scan_pdf = (FIXTURES_DIR / "pdf" / "invoice_scanned_no_text.pdf").read_bytes()
    _, batch_id, headers = _create_client_and_batch(api, tax_id="0108877665")

    up_res = _upload_file(api, batch_id, headers, "scan_fail.pdf", scan_pdf)
    assert up_res.status_code == 201
    doc_id = up_res.json()["document_id"]

    def failing_ocr_processor(job, data):
        raise jobs.JobError("ocr_timeout")

    # Attempt 1 -> ocr_timeout -> failed (will_retry=True), tạo attempt 2
    j1_id = process_one(SessionLocal, main.store, worker_id="e2e-ocr-1", processor=failing_ocr_processor)
    j1 = api.get(f"/jobs/{j1_id}", headers=headers).json()
    assert j1["status"] == "failed"
    assert j1["will_retry"] is True
    assert j1["error"]["code"] == "ocr_timeout"

    # Đưa attempt 2 & 3 đến hạn và tiếp tục lỗi ocr_timeout -> chạm ngưỡng -> dead_letter
    for attempt in (2, 3):
        with SessionLocal() as db:
            job = db.scalar(
                select(ProcessingJob).where(
                    ProcessingJob.document_id == doc_id,
                    ProcessingJob.attempt_no == attempt,
                )
            )
            job.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        jid = process_one(SessionLocal, main.store, worker_id=f"e2e-ocr-{attempt}", processor=failing_ocr_processor)
        assert jid is not None

    hist = api.get(f"/documents/{doc_id}/jobs", headers=headers).json()
    assert len(hist["items"]) == 3
    assert hist["latest"]["status"] == "dead_letter"
    assert hist["latest"]["will_retry"] is False
    assert hist["latest"]["error"]["code"] == "ocr_timeout"


def test_e2e_negative_unauthorized_and_cross_tenant_isolation(api):
    """Negative 3: Không có user (401) và truy cập chéo tenant (404) bị chặn trên mọi endpoint."""
    xml_bytes = (FIXTURES_DIR / "xml" / "tct_hdon_01_vat10_standard.xml").read_bytes()
    client_a, batch_a, headers_a = _create_client_and_batch(api, name="Client A", tax_id=CLIENT_A_TAX_ID)
    _, _, headers_b = _create_client_and_batch(api, name="Client B", tax_id=CLIENT_B_TAX_ID)

    up_res = _upload_file(api, batch_a, headers_a, "tenant_a.xml", xml_bytes)
    assert up_res.status_code == 201
    doc_a = up_res.json()["document_id"]
    job_a = api.get(f"/documents/{doc_a}/jobs", headers=headers_a).json()["latest"]["job_id"]

    # 1. Thiếu X-User -> 401
    assert api.get(f"/jobs/{job_a}").status_code == 401
    assert api.get(f"/documents/{doc_a}/jobs").status_code == 401
    assert api.get(f"/batches/{batch_a}/manifest").status_code == 401

    # 2. Client B truy cập hoặc tạo batch cho Client A -> 404 (ẩn sự tồn tại)
    assert api.get(f"/jobs/{job_a}", headers=headers_b).status_code == 404
    assert api.get(f"/documents/{doc_a}/jobs", headers=headers_b).status_code == 404
    assert api.get(f"/documents/{doc_a}", headers=headers_b).status_code == 404
    assert api.get(f"/batches/{batch_a}/manifest", headers=headers_b).status_code == 404
    assert api.post(
        "/batches",
        json={"client_id": client_a, "engagement_id": "ENG-CROSS-TENANT"},
        headers=headers_b,
    ).status_code == 404
    