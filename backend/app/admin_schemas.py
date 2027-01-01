"""Response contracts for G4T-115 (aggregate metrics and audit metadata only)."""
from typing import Literal

from pydantic import BaseModel


class AdminQueueAgeOut(BaseModel):
    stage: str
    role: str
    count: int
    known_age_count: int
    unknown_age_count: int
    oldest_age_seconds: int | None
    average_age_seconds: float | None
    overdue_after_seconds: int | None
    known_overdue_count: int | None


class AdminQueueBottleneckOut(BaseModel):
    # Oldest *known* wait, not a claim that unknown-age queues are healthy.
    oldest_known_age_seconds: int | None
    stages: list[str]
    roles: list[str]


class AdminErrorCodeOut(BaseModel):
    error_code: str
    group: str
    count: int
    last_error_at: str | None


class AdminProcessingErrorsOut(BaseModel):
    scope: str
    terminal_attempts: int
    failed_attempts: int
    retry_attempts: int
    failure_rate_percent: float | None
    by_error_code: list[AdminErrorCodeOut]


class AdminIntakeErrorCodeOut(AdminErrorCodeOut):
    outcome: str


class AdminIntakeErrorsOut(BaseModel):
    scope: str
    recorded_receipts: int
    by_outcome: dict[str, int]
    rejected_or_quarantined: int
    rejected_or_quarantined_rate_percent: float | None
    by_error_code: list[AdminIntakeErrorCodeOut]


class AdminValidationCountsOut(BaseModel):
    evaluated_checks: int
    failed_checks: int
    warning_checks: int
    not_evaluated_checks: int
    failure_rate_percent: float | None


class AdminValidationRuleOut(BaseModel):
    scope: str
    rule_code: str
    status: str
    count: int
    last_issue_at: str | None


class AdminValidationIssuesOut(BaseModel):
    scope: str
    by_scope: dict[str, AdminValidationCountsOut]
    by_rule_code: list[AdminValidationRuleOut]


class AdminCorrectionWorkloadOut(BaseModel):
    reviewer_documents: int
    documents_pending_correction: int
    fields_pending_correction: int
    conflict_fields: int
    requester_flagged_fields: int
    fields_with_current_validation_issues: int
    blocking_priority_documents: int
    review_priority_documents: int
    reviewer_documents_without_run: int
    known_wait_count: int
    unknown_wait_count: int
    oldest_reviewer_wait_seconds: int | None


class AdminPagesProcessedOut(BaseModel):
    ocr_observed_pages: int
    ocr_pages_with_text: int
    ocr_pages_without_text: int
    ocr_later_attempt_pages: int
    ocr_pages_unknown_attempt: int
    ocr_rows_missing_page_identity: int
    ocr_failed_runs_without_page_results: int
    ocr_physical_usage_status: str
    ocr_pilot_limit_status: str
    actual_cost_status: str
    xml_finished_runs: int
    xml_succeeded_runs: int
    xml_failed_runs: int


class AdminIntakeManifestOut(BaseModel):
    recorded_documents: int
    recorded_submissions: int
    documents_missing_origin_receipt: int
    accepted_or_duplicate_receipts_without_valid_document: int
    batches_with_recorded_link_mismatch: int
    expected_input_manifest_status: str
    external_count_mismatch: int | None
    export_reconciliation_status: str


class AdminExportReconciliationOut(BaseModel):
    status: str
    reason: str | None
    mismatched_rows: int | None
    duplicate_rows: int | None
    missing_rows: int | None
    rejected_rows: int | None


class AdminOperationsOut(BaseModel):
    calculated_at: str
    queue_age: list[AdminQueueAgeOut]
    bottleneck: AdminQueueBottleneckOut
    processing_errors: AdminProcessingErrorsOut
    intake_errors: AdminIntakeErrorsOut
    validation_issues: AdminValidationIssuesOut
    correction_workload: AdminCorrectionWorkloadOut
    pages_processed: AdminPagesProcessedOut
    intake_manifest: AdminIntakeManifestOut
    export_reconciliation: AdminExportReconciliationOut


class AdminTrendDayOut(BaseModel):
    date: str
    received: int
    succeeded_jobs: int
    failed_jobs: int
    retries: int


class AdminDashboardOut(BaseModel):
    total_documents: int
    total_batches: int
    total_engagements: int
    processed_documents: int
    failed_documents: int
    failed_jobs: int
    retry_jobs: int
    document_status: dict[str, int]
    job_status: dict[str, int]
    trend: list[AdminTrendDayOut]
    timezone: Literal["UTC"]
    operations: AdminOperationsOut


class AdminAuditItemOut(BaseModel):
    source: Literal["tenant", "account", "setting"]
    id: str | None
    created_at: str
    actor: str | None
    action: str
    object_type: str
    object_id: str | None
    client_id: str | None
    correlation_id: str | None
    outcome: str


class AdminAuditPageOut(BaseModel):
    items: list[AdminAuditItemOut]
    total: int
    limit: int
    offset: int
    timezone: Literal["UTC"]
    coverage: str


class AdminHealthComponentOut(BaseModel):
    component: Literal["database", "worker", "ocr", "storage"]
    status: Literal["healthy", "unhealthy", "unavailable"]
    scope: str
    reason: str | None
    last_checked_at: str | None
    latency_ms: float | None
    uptime_percent: float | None
    error_rate: float | None
    last_activity_at: str | None = None
    queued_jobs: int | None = None
    running_jobs: int | None = None
    expired_leases: int | None = None


class AdminBackupOut(BaseModel):
    status: str
    last_backup_at: str | None
    last_restore_verified_at: str | None
    reason: str | None


class AdminSystemHealthOut(BaseModel):
    checked_at: str
    components: list[AdminHealthComponentOut]
    backup: AdminBackupOut
