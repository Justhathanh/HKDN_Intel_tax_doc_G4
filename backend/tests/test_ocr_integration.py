"""Kiểm thử tích hợp OCR & document handlers trong worker pipeline (G4T-90).

Chỉ sử dụng dataset chính thức G4T-42 (`tests/fixtures`) và nội dung kỹ thuật trung tính, không tự tạo dữ liệu giả.
"""
import hashlib
import io
import json
import time
import uuid
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from sqlalchemy import select

from app import jobs, main, worker
from app.db import SessionLocal
from app.domain_models import DocumentValidation, ExtractedField, ExtractionRun
from app.extraction import extract_processor
from app.models import Document, ProcessingJob
from app.ocr_handler import OcrError, is_ocr_available

FIXTURES = Path(__file__).parent / "fixtures"
GROUND_TRUTH = json.loads((FIXTURES / "ground_truth.json").read_text(encoding="utf-8"))["files"]

DIGITAL_PDF = "invoice_digital_text_layer.pdf"
SCANNED_PDF = "invoice_scanned_no_text.pdf"
SCAN_IMAGE = "invoice_scan_clean.png"


def _official(name: str) -> bytes:
    return (FIXTURES / GROUND_TRUTH[name]["relative_path"]).read_bytes()


def _tax_id(name: str) -> str:
    meta = GROUND_TRUTH[name]
    if "client_tax_id" in meta:
        return meta["client_tax_id"]
    fields = meta.get("fields", {})
    return fields.get("buyer_tax_id") or fields.get("seller_tax_id") or GROUND_TRUTH[DIGITAL_PDF]["fields"]["buyer_tax_id"]


def _mixed_official_pdf() -> bytes:
    """Ghép trong RAM từ 2 trang chính thức G4T-42: trang 1 có chữ, trang 2 là trang scan."""
    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(_official(DIGITAL_PDF))).pages[0])
    writer.add_page(PdfReader(io.BytesIO(_official(SCANNED_PDF))).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _upload(api, filename: str, data: bytes, tax_id: str) -> str:
    head = {"X-User": "u-ocr"}
    cid = api.post("/clients", json={"name": "KH", "tax_id": tax_id}, headers=head).json()["id"]
    head["X-Client-Ids"] = cid
    bid = api.post("/batches", json={"client_id": cid, "engagement_id": "E-OCR"}, headers=head).json()["id"]
    res = api.post(
        f"/batches/{bid}/documents",
        files={"file": (filename, data)},
        headers={**head, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert res.status_code == 201, res.json()
    return res.json()["document_id"]


def test_image_ocr_succeeds_and_saves_extracted_field(api):
    doc_id = _upload(api, SCAN_IMAGE, _official(SCAN_IMAGE), _tax_id(SCAN_IMAGE))

    def neutral_ocr(_img):
        return ("kiem tra ocr", 0.94)

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=neutral_ocr),
    )
    assert job_id is not None

    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        assert job.status == jobs.JobStatus.SUCCEEDED
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id))
        assert run.status == "needs_review"
        assert run.metadata_json["document_type"] == "unknown"
        field = db.scalar(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id, ExtractedField.field_name == "page_text"))
        assert field.extraction_method == "ocr"
        assert float(field.confidence) == pytest.approx(0.94)
        assert field.normalized_value == "kiem tra ocr"
        validation_rules = set(db.scalars(
            select(DocumentValidation.rule_code).where(DocumentValidation.document_id == doc_id)
        ).all())
        assert "document_type_identified" in validation_rules
        assert "required_fields_present" in validation_rules
        assert "ocr_field_confidence_thresholds" in validation_rules
        assert "no_field_conflicts" in validation_rules
        assert "whole_document_checks" not in validation_rules


def test_digital_pdf_skips_ocr_and_keeps_pdf_text_method(api):
    doc_id = _upload(api, DIGITAL_PDF, _official(DIGITAL_PDF), _tax_id(DIGITAL_PDF))

    def fail_if_called(_img):
        raise AssertionError("Không được gọi OCR cho trang PDF đã có lớp chữ!")

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=fail_if_called),
    )

    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id))
        assert run.status == "succeeded"
        field = db.scalar(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id, ExtractedField.field_name == "page_text"))
        assert field.extraction_method == "pdf_text"
        validation_rules = set(db.scalars(
            select(DocumentValidation.rule_code).where(DocumentValidation.document_id == doc_id)
        ).all())
        assert "document_type_identified" in validation_rules
        assert "pdf_text_layer_available" in validation_rules
        assert "required_fields_present" in validation_rules
        assert "ocr_field_confidence_thresholds" in validation_rules
        assert "no_field_conflicts" in validation_rules
        assert "whole_document_checks" not in validation_rules


def test_mixed_pdf_uses_pdf_text_and_ocr_by_page(api):
    doc_id = _upload(api, "mixed_official.pdf", _mixed_official_pdf(), _tax_id(DIGITAL_PDF))

    def neutral_ocr(_img):
        return ("kiem tra ocr", 0.88)

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=neutral_ocr),
    )

    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id))
        assert run.status in {"succeeded", "needs_review"}
        fields = list(db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id, ExtractedField.field_name == "page_text")))
        by_page = {f.source_anchor["page_number"]: f for f in fields}
        assert by_page[1].extraction_method == "pdf_text"
        assert by_page[2].extraction_method == "ocr"
        assert by_page[2].normalized_value == "kiem tra ocr"


def test_low_confidence_ocr_marks_run_needs_review(api, monkeypatch):
    monkeypatch.setenv("OCR_LOW_CONFIDENCE_THRESHOLD", "0.75")
    doc_id = _upload(api, SCAN_IMAGE, _official(SCAN_IMAGE), _tax_id(SCAN_IMAGE))

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=lambda _img: ("kiem tra ocr", 0.55)),
    )

    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id))
        assert run.status == "needs_review"
        assert run.metadata_json["needs_review"] is True


def test_ocr_transient_error_and_budget_timeout_trigger_retry(api, monkeypatch):
    doc_id = _upload(api, SCAN_IMAGE, _official(SCAN_IMAGE), _tax_id(SCAN_IMAGE))

    def timeout_ocr(_img):
        raise OcrError("ocr_timeout")

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=timeout_ocr),
    )

    with SessionLocal() as db:
        all_jobs = jobs.list_document_jobs(db, doc_id)
        assert len(all_jobs) == 2
        assert all_jobs[0].id == job_id
        assert all_jobs[0].status == jobs.JobStatus.FAILED
        assert all_jobs[0].error_code == "ocr_timeout"
        assert all_jobs[0].error_retryable is True
        assert all_jobs[1].status == jobs.JobStatus.QUEUED
        assert all_jobs[1].attempt_no == 2

    monkeypatch.setenv("OCR_MAX_DOCUMENT_SECONDS", "0.01")
    scan_doc_id = _upload(api, SCANNED_PDF, _official(SCANNED_PDF), _tax_id(SCANNED_PDF))

    def slow_ocr(_img):
        time.sleep(0.05)
        return ("kiem tra ocr", 0.90)

    scan_job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=slow_ocr),
    )
    with SessionLocal() as db:
        scan_job = db.get(ProcessingJob, scan_job_id)
        assert scan_job.error_code == "ocr_timeout"
        assert scan_job.error_retryable is True


@pytest.mark.skipif(not is_ocr_available(), reason="Tesseract OCR binary chưa được cài trên máy")
@pytest.mark.parametrize("fixture_name", [SCAN_IMAGE, SCANNED_PDF, "invoice_vat10_retail.jpg"])
def test_real_tesseract_ocr_on_official_dataset(api, monkeypatch, fixture_name):
    """Chạy Tesseract OCR thật trên file dataset chính thức G4T-42 khi máy có cài Tesseract."""
    monkeypatch.setenv("OCR_ENABLED", "1")
    meta = GROUND_TRUTH[fixture_name]
    doc_id = _upload(api, fixture_name, _official(fixture_name), _tax_id(fixture_name))

    job_id = worker.process_one(SessionLocal, main.store, worker_id="test-worker")
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        assert job.status == jobs.JobStatus.SUCCEEDED
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id))
        assert run.status in {"succeeded", "needs_review"}
        field = db.scalar(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id, ExtractedField.field_name == "page_text"))
        assert field.extraction_method == "ocr"
        assert field.normalized_value
        assert field.source_anchor["page_number"] == 1
        assert field.raw_value
        for key, expected in meta["fields"].items():
            text = field.normalized_value
            if key == "gross_total":
                text = text.replace(".", "").replace(",", "")
            assert str(expected) in text, f"{fixture_name}: missing {key}"
        doc = db.get(Document, doc_id)
        assert main.store.get(doc.storage_key) == _official(fixture_name)


def test_scan_pages_keep_order_and_original_bytes(api):
    """G4T-49 / OCR-004, OCR-013: phân biệt hai trang bằng kích thước bản scan."""
    reader = PdfReader(io.BytesIO(_official(SCANNED_PDF)))
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    # Tiền xử lý tự xoay ảnh. Cắt bản sao trang 2 thành hình vuông để nhận diện ổn định.
    second = writer.add_page(reader.pages[0])
    second.cropbox.upper_right = (second.cropbox.width, second.cropbox.width)
    output = io.BytesIO()
    writer.write(output)
    data = output.getvalue()
    doc_id = _upload(api, "two_scans.pdf", data, _tax_id(SCANNED_PDF))

    def read_shape(image):
        return ("square page" if abs(image.width - image.height) < 5 else "rectangular page", 0.98)

    job_id = worker.process_one(
        SessionLocal, main.store, worker_id="qa-49",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=read_shape),
    )
    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(
            ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id,
        ))
        assert run is not None and run.status == "needs_review"
        assert run.metadata_json["document_type"] == "unknown"
        fields = db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id))
        pages = sorted((f.source_anchor["page_number"], f.raw_value) for f in fields)
        assert pages == [(1, "rectangular page"), (2, "square page")]
        doc = db.get(Document, doc_id)
        assert doc.sha256 == hashlib.sha256(data).hexdigest()
        assert main.store.get(doc.storage_key) == data


def test_empty_ocr_output_fails_without_inventing_fields(api):
    """G4T-49 / OCR-010: ảnh hợp lệ nhưng engine không đọc được chữ."""
    data = _official(SCAN_IMAGE)
    doc_id = _upload(api, SCAN_IMAGE, data, _tax_id(SCAN_IMAGE))
    job_id = worker.process_one(
        SessionLocal, main.store, worker_id="qa-49",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=lambda image: ("", 0.0)),
    )
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        assert job.status == jobs.JobStatus.DEAD_LETTER
        assert job.error_code == "parser_error"
        run = db.scalar(select(ExtractionRun).where(
            ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id,
        ))
        assert run is not None and run.status == "failed"
        assert db.scalar(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id)) is None
        assert main.store.get(db.get(Document, doc_id).storage_key) == data
