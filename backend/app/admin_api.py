from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auth import User, current_user
from .authz import require_system, CLIENT_LIST_ALL
from .db import get_db
from .models import Batch, Document, ProcessingJob, Engagement
from .states import State
from .jobs import JobStatus

router = APIRouter(prefix="/admin", tags=["Admin"])


@router.get("/dashboard")
def admin_dashboard(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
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
    }
