"""Tiến trình chạy nền lấy việc từ hàng đợi processing_jobs (G4T-69, G4T-70, G4T-5).

Tuân thủ:
- Đọc bản gốc ở chế độ chỉ đọc và kiểm tra lại SHA-256 trước khi xử lý (ING 04).
- Không ghi log hay lưu nội dung tài liệu / stack trace thô vào database (SEC 04).
- Cập nhật trạng thái Document qua states.transition_document và ghi nhận StateEvent (G4T-5).
"""
import logging
import os
import signal
import socket
import time
import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import audit, jobs, safety
from .db import SessionLocal
from .extraction import extract_processor
from .models import Document, ProcessingJob, Submission
from .review import route_after_job
from .states import State, transition_document
from .storage import LocalWriteOnceStore, create_store

logger = logging.getLogger("thtax.worker")

ProcessorFn = Callable[[ProcessingJob, bytes], str]


def default_processor(job: ProcessingJob, data: bytes) -> str:
    """Bộ xử lý mặc định: trích xuất thật (app/extraction.py, G4T-61)."""
    return extract_processor(job, data)


def _sync_document_processing(db: Session, document: Document, worker_id: str) -> None:
    """Chuyển tài liệu sang PROCESSING khi worker bắt đầu chạy job."""
    current = State(document.status)
    if current in (State.RECEIVED, State.NEEDS_REVIEW, State.FAILED):
        transition_document(db, document, State.PROCESSING, actor=worker_id, reason="job_started")


def _sync_document_finished(
    db: Session,
    document: Document,
    worker_id: str,
    target: State,
    reason: str,
) -> None:
    """Chuyển tài liệu sang NEEDS_REVIEW (thành công) hoặc FAILED (dead_letter)."""
    current = State(document.status)
    if current == State.RECEIVED:
        transition_document(db, document, State.PROCESSING, actor=worker_id, reason="job_started")
        current = State.PROCESSING
    if current == State.PROCESSING:
        transition_document(db, document, target, actor=worker_id, reason=reason)


def _log_job_failure(job: ProcessingJob, retry: ProcessingJob | None) -> None:
    try:
        correlation_id = str(uuid.UUID(job.correlation_id))
    except (ValueError, TypeError, AttributeError):
        correlation_id = "redacted"

    logger.warning(
        "job_failed job_id=%s document_id=%s correlation_id=%s attempt_no=%s "
        "status=%s error_code=%s will_retry=%s",
        job.id, job.document_id, correlation_id, job.attempt_no,
        job.status, jobs.safe_error(job.error_code)[0], retry is not None,
    )


def process_one(
    session_factory: sessionmaker[Session],
    store: LocalWriteOnceStore,
    worker_id: str,
    job_type: str = "extract",
    processor: ProcessorFn = default_processor,
) -> str | None:
    """Nhận và xử lý tối đa một job đến hạn; trả về job_id nếu có việc, ngược lại trả None."""
    with session_factory() as db:
        job = jobs.claim_next(db, worker_id=worker_id, job_type=job_type)
        if job is None:
            db.commit()
            return None
        doc = db.get(Document, job.document_id)
        if doc is not None:
            _sync_document_processing(db, doc, worker_id)
        db.commit()
        job_id = job.id

    with session_factory() as db:
        job = db.get(ProcessingJob, job_id)
        if job is None:
            return None
        retry = None
        try:
            data = jobs.read_original(store, db, job)
            document = db.get(Document, job.document_id)
            # Re-inspect verified bytes before any OCR/classification; legacy originals too.
            verdict = safety.inspect(document.original_name, data)
            if not verdict.ok:
                audit.record(db, client_id=job.client_id, actor="service:worker",
                             cid=job.correlation_id, action="input_security_checked",
                             entity_type="document", entity_id=document.id, outcome="failure",
                             job_id=job.id, error_code=verdict.reason)
                raise jobs.JobError("unsafe_input")
            audit.record(db, client_id=job.client_id, actor="service:worker",
                         cid=job.correlation_id, action="input_security_checked",
                         entity_type="document", entity_id=document.id, job_id=job.id)
            version = processor(job, data)
            jobs.succeed(db, job, processor_version=version)
            doc = db.get(Document, job.document_id)
            if doc is not None:
                if (
                    doc.triage_decision == "IRRELEVANT"
                    and doc.triage_reason in {"unrelated_document", "ownership_mismatch"}
                ):
                    _sync_document_finished(
                        db, doc, worker_id, target=State.REJECTED,
                        reason=doc.triage_reason,
                    )
                    audit.record(
                        db, client_id=doc.client_id, actor="service:worker", cid=job.correlation_id,
                        action="document_rejected_before_review", entity_type="document",
                        entity_id=doc.id, outcome="failure", error_code=doc.triage_reason,
                    )
                else:
                    _sync_document_finished(
                        db, doc, worker_id, target=State.NEEDS_REVIEW, reason="processing_succeeded"
                    )
        except jobs.JobError as exc:
            retry = jobs.fail(db, job, exc.code)
            doc = db.get(Document, job.document_id)
            if doc is not None and retry is None and job.status == jobs.JobStatus.DEAD_LETTER:
                safe_code = jobs.safe_error(job.error_code)[0]
                rejection_codes = {
                    "ownership_mismatch", "unsafe_input",
                    "xml_unsupported_variant", "xml_schema_invalid",
                }
                if exc.code in rejection_codes:
                    reason = (
                        "ownership_mismatch" if exc.code == "ownership_mismatch"
                        else "xml_unsupported_variant" if exc.code == "xml_unsupported_variant"
                        else "invalid_document_content"
                    )
                    _sync_document_finished(
                        db, doc, worker_id, target=State.REJECTED, reason=reason
                    )
                    for submission in db.scalars(
                        select(Submission).where(Submission.document_id == doc.id)
                    ).all():
                        submission.outcome = "rejected"
                        submission.reason = reason
                    doc.triage_decision = "IRRELEVANT"
                    doc.triage_reason = reason
                    doc.triage_by = "service:worker"
                    audit.record(
                        db, client_id=doc.client_id, actor="service:worker", cid=job.correlation_id,
                        action="document_rejected_before_review", entity_type="document", entity_id=doc.id,
                        outcome="failure", error_code=exc.code,
                    )
                else:
                    _sync_document_finished(
                        db, doc, worker_id, target=State.FAILED, reason=f"processing_failed:{safe_code}"
                    )
        except Exception:
            db.rollback()
            job = db.get(ProcessingJob, job_id)
            if job is not None:
                retry = jobs.fail(db, job, "internal_error")
                doc = db.get(Document, job.document_id)
                if doc is not None and retry is None and job.status == jobs.JobStatus.DEAD_LETTER:
                    safe_code = jobs.safe_error(job.error_code)[0]
                    _sync_document_finished(
                        db, doc, worker_id, target=State.FAILED, reason=f"processing_failed:{safe_code}"
                    )
        db.commit()
        if job is not None and job.status in (jobs.JobStatus.FAILED, jobs.JobStatus.DEAD_LETTER):
            _log_job_failure(job, retry)
    _route_review_queue(session_factory, job_id, worker_id)
    return job_id


def _route_review_queue(session_factory: sessionmaker[Session], job_id: str, worker_id: str) -> None:
    """G4T-98: xếp tài liệu vào queue review theo kết quả job (transaction riêng, lỗi không làm hỏng job)."""
    try:
        with session_factory() as db:
            job = db.get(ProcessingJob, job_id)
            document = db.get(Document, job.document_id) if job is not None else None
            if document is None or document.status == State.REJECTED:
                return
        route_after_job(session_factory, job_id, actor=worker_id)
    except Exception as exc:  # noqa: BLE001 - queue tính lại được ở lần thao tác sau; không để worker dừng
        logger.warning("review_routing_failed job_id=%s error=%s", job_id, type(exc).__name__)


def run_forever(
    session_factory: sessionmaker[Session] = SessionLocal,
    store: LocalWriteOnceStore | None = None,
    worker_id: str | None = None,
    poll_interval: float = 1.0,
    reclaim_interval: float = 30.0,
    processor: ProcessorFn = default_processor,
) -> None:
    """Vòng lặp chạy nền liên tục; dừng an toàn khi nhận SIGINT hoặc SIGTERM."""
    store = store or create_store()
    worker_id = worker_id or f"worker-{socket.gethostname()}-{os.getpid()}"
    stop = False

    def _handle_stop(signum: int, _frame: object) -> None:
        nonlocal stop
        logger.info("worker_stopping worker_id=%s signal=%s", worker_id, signum)
        stop = True

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    logger.info("worker_started worker_id=%s poll_interval=%ss", worker_id, poll_interval)
    last_reclaim = 0.0

    while not stop:
        now = time.monotonic()
        if now - last_reclaim >= reclaim_interval:
            with session_factory() as db:
                reclaimed = jobs.reclaim_expired(db)
                db.commit()
                if reclaimed:
                    logger.info("reclaimed_expired_jobs count=%s", len(reclaimed))
            last_reclaim = now

        processed = process_one(session_factory, store, worker_id=worker_id, processor=processor)
        if processed is None and not stop:
            time.sleep(poll_interval)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    interval = float(os.getenv("QUEUE_POLL_INTERVAL", "1.0"))
    run_forever(poll_interval=interval)
    