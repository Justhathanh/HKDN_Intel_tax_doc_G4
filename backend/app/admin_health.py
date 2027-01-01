"""Read-only G4T-115 operational probes.

Results describe only the tested capability and process. A job timestamp is
not a Worker heartbeat; a storage configuration probe is not a backup or
write/read/delete verification. Do not infer uptime or provider error rates
from a single check. No document contents or credential/error text returned.
"""
import os
from datetime import datetime, timezone
from time import monotonic

from sqlalchemy import case, func, select, text

from .auth import User
from .authz import CLIENT_LIST_ALL, require_system
from .jobs import JobStatus
from .models import ProcessingJob
from .ocr_handler import is_ocr_enabled
from .storage import LocalWriteOnceStore, S3WriteOnceStore


class _ProbeUnavailable(Exception):
    pass


def _utc(value):
    if value is None:
        return None
    return (value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _now():
    return datetime.now(timezone.utc)


def _unavailable(component, scope, reason):
    return {
        "component": component, "status": "unavailable", "scope": scope,
        "reason": reason, "last_checked_at": None, "latency_ms": None,
        "uptime_percent": None, "error_rate": None,
    }


def _probe(component, scope, check):
    result = _unavailable(component, scope, None)
    start = monotonic()
    try:
        check()
    except _ProbeUnavailable as exc:
        # Only fixed, local reason codes are ever passed to this exception.
        result["reason"] = str(exc)
    except Exception:
        # Never expose exception messages (DSNs, paths, credentials, etc.).
        result.update(status="unhealthy", reason="probe_failed")
    else:
        result.update(status="healthy", reason=None)
    result.update(last_checked_at=_utc(_now()), latency_ms=round((monotonic() - start) * 1000, 2))
    return result


def _database_probe(session_factory):
    with session_factory() as db:
        if db.scalar(text("SELECT 1")) != 1:
            raise RuntimeError("unexpected_probe_result")


def _worker_unavailable(reason):
    result = _unavailable("worker", "persisted_job_activity", reason)
    result.update(last_activity_at=None, queued_jobs=None, running_jobs=None, expired_leases=None)
    return result


def _worker_evidence(session_factory):
    result = _worker_unavailable("no_heartbeat")
    try:
        with session_factory() as db:
            now = _now()
            job = ProcessingJob
            started, finished, queued, running, expired = db.execute(select(
                func.max(job.started_at), func.max(job.finished_at),
                func.count(case((job.status == JobStatus.QUEUED, 1))),
                func.count(case((job.status == JobStatus.RUNNING, 1))),
                func.count(case(((job.status == JobStatus.RUNNING) & (job.lease_expires_at <= now), 1))),
            )).one()
        timestamps = [v for v in (_utc(started), _utc(finished)) if v is not None]
        result.update(last_activity_at=max(timestamps, default=None),
                      queued_jobs=int(queued), running_jobs=int(running), expired_leases=int(expired))
        if expired:
            result["reason"] = "expired_job_leases_no_heartbeat"
    except Exception:
        result["reason"] = "job_evidence_unavailable"
    return result


def _local_storage_check(store):
    # Read-only directory access. Never list names in the response, create a
    # probe object, or touch original evidence.
    try:
        with os.scandir(store.root) as contents:
            next(contents, None)
    except FileNotFoundError:
        raise _ProbeUnavailable("storage_root_missing") from None


def _s3_storage_check(store):
    # Use the actual configured store client and the existing least-privilege
    # read-only bucket-lock capability. No writes and no new permissions.
    config = store.client.get_object_lock_configuration(Bucket=store.bucket)["ObjectLockConfiguration"]
    retention = config.get("Rule", {}).get("DefaultRetention", {})
    if config.get("ObjectLockEnabled") != "Enabled" or retention.get("Mode") != "COMPLIANCE" or not (
        retention.get("Days", 0) > 0 or retention.get("Years", 0) > 0
    ):
        raise RuntimeError("invalid_storage_lock")


def _storage_probe(store):
    if isinstance(store, LocalWriteOnceStore):
        return _probe("storage", "api_local_directory_read", lambda: _local_storage_check(store))
    if isinstance(store, S3WriteOnceStore):
        # The existing SDK connection/retry timeouts apply to this explicit
        # health check; do not execute it on every dashboard metrics refresh.
        return _probe("storage", "s3_bucket_lock_configuration", lambda: _s3_storage_check(store))
    return _unavailable("storage", "unsupported_store", "no_probe")


def _ocr_check():
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        raise _ProbeUnavailable("ocr_dependency_missing") from None
    # Real engine invocation on a tiny synthetic image with the languages
    # actually used by this process. This validates invocation, not OCR quality.
    # No original document data is read. Bound the engine invocation time.
    data = pytesseract.image_to_data(
        Image.new("RGB", (160, 80), "white"),
        lang=os.getenv("OCR_LANG", "vie+eng"),
        timeout=5, output_type=pytesseract.Output.DICT,
    )
    if not isinstance(data, dict) or "text" not in data:
        raise RuntimeError("unexpected_ocr_probe_result")


def _ocr_probe():
    scope = "api_process_tesseract_synthetic_inference"
    if not is_ocr_enabled():
        return _unavailable("ocr", scope, "ocr_disabled_in_api_process")
    return _probe("ocr", scope, _ocr_check)


def admin_system_health(user: User, *, session_factory, store) -> dict:
    """Explicit on-demand health inspection; no new routes in this phase."""
    require_system(user, CLIENT_LIST_ALL)
    database = _probe("database", "sql_select_1", lambda: _database_probe(session_factory))
    worker = (_worker_evidence(session_factory) if database["status"] == "healthy"
              else _worker_unavailable("database_unavailable"))
    return {
        "checked_at": _utc(_now()),
        "components": [database, worker, _ocr_probe(), _storage_probe(store)],
        "backup": {"status": "unavailable", "last_backup_at": None,
                   "last_restore_verified_at": None, "reason": "no_backup_restore_evidence"},
    }
