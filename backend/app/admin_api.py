from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auth import User, current_user
from .authz import require_system, CLIENT_LIST_ALL
from .db import SessionLocal, get_db
from .admin_audit_query import admin_audit_page
from .admin_health import admin_system_health
from .admin_metrics import processing_error_metrics, queue_age_metrics
from .admin_schemas import AdminAuditPageOut, AdminDashboardOut, AdminSystemHealthOut
from .admin_workload import (
    correction_workload, intake_error_metrics, intake_manifest_metrics,
    pages_processed_metrics, validation_issue_metrics,
)
from .models import Batch, Document, ProcessingJob, Engagement
from .states import State
from .jobs import JobStatus

router = APIRouter(prefix="/admin", tags=["Admin"])


def _operations(db: Session, overdue_after_seconds: int | None) -> dict:
    now = datetime.now(timezone.utc)
    queues = queue_age_metrics(db, now=now, overdue_after_seconds=overdue_after_seconds)
    oldest = max(
        (row["oldest_age_seconds"] for row in queues if row["oldest_age_seconds"] is not None),
        default=None,
    )
    longest = [row for row in queues if oldest is not None and row["oldest_age_seconds"] == oldest]
    return {
        "calculated_at": now.isoformat(),
        "queue_age": queues,
        "bottleneck": {
            "oldest_known_age_seconds": oldest,
            "stages": [row["stage"] for row in longest],
            "roles": sorted({row["role"] for row in longest}),
        },
        "processing_errors": processing_error_metrics(db),
        "intake_errors": intake_error_metrics(db),
        "validation_issues": validation_issue_metrics(db),
        "correction_workload": correction_workload(db, now=now),
        "pages_processed": pages_processed_metrics(db),
        "intake_manifest": intake_manifest_metrics(db),
        # G4T-114 owns reconciliation. Until its real contract is integrated,
        # missing evidence is not equivalent to zero mismatches.
        "export_reconciliation": {
            "status": "unavailable",
            "reason": "export_reconciliation_contract_not_integrated",
            "mismatched_rows": None,
            "duplicate_rows": None,
            "missing_rows": None,
            "rejected_rows": None,
        },
    }


@router.get("/dashboard", response_model=AdminDashboardOut)
def admin_dashboard(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    overdue_after_seconds: int | None = Query(
        None, ge=1, le=31536000,
        description="Caller-supplied alert threshold in seconds; not an approved SLA. Omit if unknown.",
    ),
):
    """Aggregate-only Admin overview. Legacy totals and trend are preserved."""
    require_system(user, CLIENT_LIST_ALL)

    def count(model, *conditions):
        return int(db.scalar(
            select(func.count()).select_from(model).where(*conditions)
        ) or 0)

    document_status = {state.value: 0 for state in State}

    for status, total in db.execute(
        select(Document.status, func.count(Document.id))
        .group_by(Document.status)
    ):
        if status in document_status:
            document_status[status] = total

    job_status = {state.value: 0 for state in JobStatus}

    for status, total in db.execute(
        select(ProcessingJob.status, func.count(ProcessingJob.id))
        .group_by(ProcessingJob.status)
    ):
        if status in job_status:
            job_status[status] = total

    processed = db.scalar(
        select(func.count(func.distinct(ProcessingJob.document_id)))
        .where(ProcessingJob.status == JobStatus.SUCCEEDED)
    ) or 0

    today = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    trend = []

    for offset in range(6, -1, -1):
        start = today - timedelta(days=offset)
        end = start + timedelta(days=1)

        trend.append({
            "date": start.date().isoformat(),
            "received": count(
                Document,
                Document.received_at >= start,
                Document.received_at < end,
            ),
            "succeeded_jobs": count(
                ProcessingJob,
                ProcessingJob.status == JobStatus.SUCCEEDED,
                ProcessingJob.finished_at >= start,
                ProcessingJob.finished_at < end,
            ),
            "failed_jobs": count(
                ProcessingJob,
                ProcessingJob.status.in_([
                    JobStatus.FAILED,
                    JobStatus.DEAD_LETTER,
                ]),
                ProcessingJob.finished_at >= start,
                ProcessingJob.finished_at < end,
            ),
            "retries": count(
                ProcessingJob,
                ProcessingJob.retry_of_job_id.is_not(None),
                ProcessingJob.created_at >= start,
                ProcessingJob.created_at < end,
            ),
        })

    return {
        "total_documents": count(Document),
        "total_batches": count(Batch),
        "total_engagements": count(Engagement),
        "processed_documents": int(processed),
        "failed_documents": document_status["failed"],
        "failed_jobs": (
            job_status["failed"] + job_status["dead_letter"]
        ),
        "retry_jobs": count(
            ProcessingJob,
            ProcessingJob.retry_of_job_id.is_not(None),
        ),
        "document_status": document_status,
        "job_status": job_status,
        "trend": trend,
        "timezone": "UTC",
        "operations": _operations(db, overdue_after_seconds),
    }


@router.get("/audit-logs", response_model=AdminAuditPageOut)
def admin_audit_logs(
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    actor: str | None = Query(None, min_length=1, max_length=128, description="Literal case-insensitive substring"),
    action: str | None = Query(None, min_length=1, max_length=64, description="Exact action code"),
    object_type: str | None = Query(None, min_length=1, max_length=64, description="Exact object type"),
    object_id: str | None = Query(None, min_length=1, max_length=128, description="Literal case-insensitive substring"),
    start: datetime | None = Query(None, description="Inclusive UTC start; a naive timestamp is UTC"),
    end: datetime | None = Query(None, description="Exclusive UTC end; a naive timestamp is UTC"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=100000),
):
    """Paginated persisted audit metadata, never raw document or credential values."""
    require_system(user, CLIENT_LIST_ALL)
    response.headers["Cache-Control"] = "no-store"
    try:
        return admin_audit_page(
            db, user, actor=actor, action=action, object_type=object_type,
            object_id=object_id, start=start, end=end, limit=limit, offset=offset,
        )
    except ValueError as exc:
        if str(exc) in {"invalid_pagination", "invalid_audit_filter", "invalid_time_range"}:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        raise


@router.get("/system-health", response_model=AdminSystemHealthOut, response_model_exclude_unset=True)
def admin_health(
    response: Response,
    user: User = Depends(current_user),
):
    """On-demand read-only probes; unknown capability is never reported healthy."""
    require_system(user, CLIENT_LIST_ALL)
    # The registered application's actual store, not a second instance.
    from .main import store

    response.headers["Cache-Control"] = "no-store"
    return admin_system_health(user, session_factory=SessionLocal, store=store)
