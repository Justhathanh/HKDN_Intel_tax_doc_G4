"""Kiểm thử tích hợp OCR & document handlers trong worker pipeline (G4T-90)."""
import io
import uuid

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from sqlalchemy import select

from app import jobs, main, worker
from app.db import SessionLocal
from app.domain_models import ExtractedField, ExtractionRun
from app.extraction import extract_processor
from app.models import ProcessingJob
from app.ocr_handler import OcrError


def _make_png_bytes(color: str = "white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 80), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _make_digital_pdf_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, text)
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_scanned_pdf_bytes() -> bytes:
    """Tạo PDF 1 trang chỉ chứa ảnh (không có lớp chữ) để giả lập PDF scan."""
    png = _make_png_bytes()
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawImage(ImageReader(io.BytesIO(png)), 72, 600, width=200, height=80)
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_mixed_pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(_make_digital_pdf_bytes("Trang 1 hoa don dien tu co san lop chu 2026"))).pages[0])
    writer.add_page(PdfReader(io.BytesIO(_make_scanned_pdf_bytes())).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _upload(api, filename: str, data: bytes) -> str:
    head = {"X-User": "u-ocr"}
    cid = api.post("/clients", json={"name": "Cong ty OCR", "tax_id": "0101234567"}, headers=head).json()["id"]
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
    doc_id = _upload(api, "hoa_don_chup.png", _make_png_bytes())

    def fake_ocr(_img):
        return ("HOA DON GTGT SO 0001234 MST 0101234567", 0.94)

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=fake_ocr),
    )
    assert job_id is not None

    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        assert job.status == jobs.JobStatus.SUCCEEDED
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id))
        assert run.status == "succeeded"
        field = db.scalar(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id))
        assert field.extraction_method == "ocr"
        assert float(field.confidence) == pytest.approx(0.94)
        assert "0001234" in field.normalized_value


def test_digital_pdf_skips_ocr_and_keeps_pdf_text_method(api):
    doc_id = _upload(api, "hoa_don_dien_tu.pdf", _make_digital_pdf_bytes("Hoa don dien tu co san lop chu doc duoc ngay 2026"))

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
        field = db.scalar(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id))
        assert field.extraction_method == "pdf_text"


def test_mixed_pdf_uses_pdf_text_and_ocr_by_page(api):
    doc_id = _upload(api, "ho_so_hon_hop.pdf", _make_mixed_pdf_bytes())

    def fake_ocr(_img):
        return ("Noi dung trang 2 duoc trich xuat bang OCR", 0.88)

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=fake_ocr),
    )

    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id))
        assert run.status == "succeeded"
        fields = list(db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id)))
        by_page = {f.source_anchor["page_number"]: f for f in fields}
        assert by_page[1].extraction_method == "pdf_text"
        assert by_page[2].extraction_method == "ocr"
        assert "OCR" in by_page[2].normalized_value


def test_ocr_transient_error_triggers_retry(api):
    doc_id = _upload(api, "anh_timeout.png", _make_png_bytes())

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
        