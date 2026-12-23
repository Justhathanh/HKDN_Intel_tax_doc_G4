"""Kiểm thử tích hợp hàng đợi nền và enqueue khi tải tài liệu (G4T-69, G4T-70, G4T-71)."""
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import main, safety
from app.db import Base
from app.domain_models import ExtractionRun, TaxEntity
from app.errors import ApiError
from app.jobs import JobError, JobStatus
from app.models import Batch, Client, Document, ProcessingJob
from app.states import State
from app.storage import LocalWriteOnceStore
from app.worker import process_one

SAMPLE_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<HSoThueDTu><HSoKhaiThue><TTinChung><TTinTKhaiThue><TKhaiThue><maTKhai>01/GTGT</maTKhai></TKhaiThue></TTinTKhaiThue></TTinChung></HSoKhaiThue></HSoThueDTu>
"""


def _setup_env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionTesting = sessionmaker(bind=engine, expire_on_commit=False)
    store = LocalWriteOnceStore(str(tmp_path / "originals"))

    with SessionTesting() as db:
        client = Client(name="Cong ty Test", tax_id="0108877665")
        db.add(client)
        db.flush()
        entity = TaxEntity(
            client_id=client.id,
            tax_id=client.tax_id,
            legal_name="Cong ty Test",
            is_active=True,
        )
        db.add(entity)
        db.flush()
        batch = Batch(
            client_id=client.id,
            entity_id=entity.id,
            engagement_id="ENG-2026",
            created_by="thuan",
        )
        db.add(batch)
        db.commit()
        client_id, batch_id = client.id, batch.id

    user = SimpleNamespace(name="thuan")
    return SessionTesting, store, client_id, batch_id, user


def test_eligible_upload_enqueues_job_without_blocking(tmp_path, monkeypatch):
    SessionTesting, store, _, batch_id, user = _setup_env(tmp_path)
    monkeypatch.setattr(main, "store", store)

    digest = hashlib.sha256(SAMPLE_XML).hexdigest()
    verdict = safety.inspect("to_khai.xml", SAMPLE_XML)

    with SessionTesting() as db:
        batch = db.get(Batch, batch_id)
        resp = main._accept(db, batch, user, "idem-1", "to_khai.xml", SAMPLE_XML, digest, len(SAMPLE_XML), verdict)
        assert resp.status_code == 201

    with SessionTesting() as db:
        jobs_list = db.scalars(select(ProcessingJob)).all()
        assert len(jobs_list) == 1
        job = jobs_list[0]
        assert job.status == JobStatus.QUEUED
        assert job.attempt_no == 1
        assert job.input_sha256 == digest
        assert job.correlation_id


def test_quarantined_or_rejected_upload_does_not_enqueue(tmp_path, monkeypatch):
    SessionTesting, store, _, batch_id, user = _setup_env(tmp_path)
    monkeypatch.setattr(main, "store", store)

    bad_data = b"not-a-valid-tax-file"
    digest = hashlib.sha256(bad_data).hexdigest()

    with SessionTesting() as db:
        batch = db.get(Batch, batch_id)
        q_verdict = safety.Verdict(False, quarantine=True, reason="encrypted_pdf")
        with pytest.raises(ApiError):
            main._accept(db, batch, user, "idem-q", "locked.pdf", bad_data, digest, len(bad_data), q_verdict)

        r_verdict = safety.Verdict(False, quarantine=False, reason="unsupported_media_type")
        with pytest.raises(ApiError):
            main._accept(db, batch, user, "idem-r", "bad.exe", bad_data, digest, len(bad_data), r_verdict)

    with SessionTesting() as db:
        assert db.scalars(select(ProcessingJob)).all() == []


def test_duplicate_upload_does_not_create_duplicate_job(tmp_path, monkeypatch):
    SessionTesting, store, _, batch_id, user = _setup_env(tmp_path)
    monkeypatch.setattr(main, "store", store)

    digest = hashlib.sha256(SAMPLE_XML).hexdigest()
    verdict = safety.inspect("to_khai.xml", SAMPLE_XML)

    with SessionTesting() as db:
        batch = db.get(Batch, batch_id)
        main._accept(db, batch, user, "idem-1", "to_khai.xml", SAMPLE_XML, digest, len(SAMPLE_XML), verdict)
        resp_dup = main._accept(db, batch, user, "idem-2", "to_khai_copy.xml", SAMPLE_XML, digest, len(SAMPLE_XML), verdict)
        assert resp_dup.status_code == 200

    with SessionTesting() as db:
        assert len(db.scalars(select(ProcessingJob)).all()) == 1


def _accept_file(SessionTesting, batch_id, user, name, data, key):
    digest = hashlib.sha256(data).hexdigest()
    verdict = safety.inspect(name, data)
    with SessionTesting() as db:
        batch = db.get(Batch, batch_id)
        main._accept(db, batch, user, key, name, data, digest, len(data), verdict)


def test_worker_processes_queued_job_and_verifies_original(tmp_path, monkeypatch):
    """Hóa đơn XML trong dataset chính thức (G4T-42): worker parse thật rồi mới báo SUCCEEDED."""
    SessionTesting, store, _, batch_id, user = _setup_env(tmp_path)
    monkeypatch.setattr(main, "store", store)
    invoice = (Path(__file__).parent / "fixtures" / "xml" / "tct_hdon_01_vat10_standard.xml").read_bytes()
    _accept_file(SessionTesting, batch_id, user, "hoa_don.xml", invoice, "idem-1")

    processed_id = process_one(SessionTesting, store, worker_id="test-worker")
    assert processed_id is not None

    with SessionTesting() as db:
        job = db.get(ProcessingJob, processed_id)
        doc = db.get(Document, job.document_id)
        assert job.status == JobStatus.SUCCEEDED
        assert job.processor_version.startswith("xml-parser ")
        runs = db.scalars(select(ExtractionRun).where(ExtractionRun.job_id == job.id)).all()
        assert len(runs) == 1 and runs[0].status == "succeeded"
        # Trạng thái tài liệu chuyển sang NEEDS_REVIEW sau khi worker xử lý xong (G4T-5).
        assert doc.status == State.NEEDS_REVIEW


def test_worker_rejects_non_invoice_xml_instead_of_false_success(tmp_path, monkeypatch, caplog):
    """Tờ khai thuế XML không phải hóa đơn: trước đây job vẫn SUCCEEDED (báo thành công giả); nay vào
    dead_letter với mã xml_unsupported_variant và có extraction_run trạng thái failed để truy vết."""
    SessionTesting, store, _, batch_id, user = _setup_env(tmp_path)
    monkeypatch.setattr(main, "store", store)
    _accept_file(SessionTesting, batch_id, user, "to_khai.xml", SAMPLE_XML, "idem-1")

    processed_id = process_one(SessionTesting, store, worker_id="test-worker")

    with SessionTesting() as db:
        job = db.get(ProcessingJob, processed_id)
        assert (job.status, job.error_code, job.error_retryable) == (
            JobStatus.DEAD_LETTER, "xml_unsupported_variant", False)
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.job_id == job.id))
        assert (run.status, run.error_code) == ("failed", "xml_unsupported_variant")
        assert "status=dead_letter error_code=xml_unsupported_variant will_retry=False" in caplog.text
        assert f"correlation_id={job.correlation_id}" in caplog.text


def test_worker_moves_tampered_original_to_dead_letter(tmp_path, monkeypatch):
    SessionTesting, store, _, batch_id, user = _setup_env(tmp_path)
    monkeypatch.setattr(main, "store", store)

    digest = hashlib.sha256(SAMPLE_XML).hexdigest()
    verdict = safety.inspect("to_khai.xml", SAMPLE_XML)

    with SessionTesting() as db:
        batch = db.get(Batch, batch_id)
        main._accept(db, batch, user, "idem-1", "to_khai.xml", SAMPLE_XML, digest, len(SAMPLE_XML), verdict)

    stored_files = [p for p in (tmp_path / "originals").rglob("*") if p.is_file()]
    assert len(stored_files) == 1
    os.chmod(stored_files[0], 0o644)
    stored_files[0].write_bytes(b"tampered-content")

    processed_id = process_one(SessionTesting, store, worker_id="test-worker")
    assert processed_id is not None

    with SessionTesting() as db:
        job = db.get(ProcessingJob, processed_id)
        assert job.status == JobStatus.DEAD_LETTER
        assert job.error_code == "original_tampered"


def test_worker_logs_safe_retry_metadata(tmp_path, monkeypatch, caplog):
    SessionTesting, store, _, batch_id, user = _setup_env(tmp_path)
    monkeypatch.setattr(main, "store", store)
    _accept_file(SessionTesting, batch_id, user, "to_khai.xml", SAMPLE_XML, "idem-1")

    def unavailable_processor(job, data):
        raise JobError("ocr_unavailable")

    with caplog.at_level("WARNING", logger="thtax.worker"):
        processed_id = process_one(
            SessionTesting, store, worker_id="test-worker", processor=unavailable_processor,
        )

    with SessionTesting() as db:
        job = db.get(ProcessingJob, processed_id)
        retry = db.scalar(select(ProcessingJob).where(ProcessingJob.retry_of_job_id == job.id))
        assert job.status == JobStatus.FAILED
        assert retry is not None
        assert retry.correlation_id == job.correlation_id
        assert retry.attempt_no == job.attempt_no + 1

        records = [r for r in caplog.records if r.name == "thtax.worker"]
        assert len(records) == 1
        assert records[0].getMessage() == (
            f"job_failed job_id={job.id} document_id={job.document_id} "
            f"correlation_id={job.correlation_id} attempt_no=1 "
            "status=failed error_code=ocr_unavailable will_retry=True"
        )
        assert records[0].exc_info is None
        