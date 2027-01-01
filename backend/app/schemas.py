import re

from pydantic import BaseModel, Field, field_validator


TAX_ID_PATTERN = re.compile(r"^\d{10}(?:-\d{3})?$")


def normalize_tax_id(value: str) -> str:
    normalized = value.strip()
    if not TAX_ID_PATTERN.fullmatch(normalized):
        raise ValueError("Mã số thuế phải gồm 10 chữ số hoặc 10 chữ số-3 chữ số.")
    if "-" in normalized and normalized.split("-")[1] == "000":
        raise ValueError("Mã đơn vị phụ thuộc phải từ 001 đến 999.")
    return normalized


class ClientIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    tax_id: str

    @field_validator("tax_id")
    @classmethod
    def validate_tax_id(cls, value: str) -> str:
        return normalize_tax_id(value)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Tên khách hàng không được để trống.")
        return value


class BatchIn(BaseModel):
    client_id: str
    engagement_id: str
    entity_id: str | None = None


class ClientOut(BaseModel):
    id: str
    name: str
    tax_id: str


class BatchOut(BaseModel):
    id: str
    client_id: str
    engagement_id: str
    entity_id: str | None = None


class ErrorBody(BaseModel):
    error_code: str
    message: str
    submission_id: str | None = None
    document_id: str | None = None


class DocumentReceipt(BaseModel):
    document_id: str
    submission_id: str
    batch_id: str
    file_name: str
    size: int
    sha256: str
    mime_type: str
    page_count: int | None
    channel: str
    uploaded_by: str
    status: str
    duplicate: bool
    received_at: str


class DocumentOut(BaseModel):
    document_id: str
    batch_id: str
    file_name: str
    size: int
    sha256: str
    mime_type: str
    page_count: int | None
    status: str
    uploaded_by: str
    received_at: str


class ManifestItem(BaseModel):
    submission_id: str
    file_name: str
    size: int
    sha256: str | None
    outcome: str
    reason: str | None
    document_id: str | None
    status: str | None
    review_status: str | None = None
    uploaded_by: str
    received_at: str


class Manifest(BaseModel):
    batch_id: str
    submissions: int
    by_outcome: dict[str, int]
    items: list[ManifestItem]


class SubmissionHistoryItem(BaseModel):
    submission_id: str
    batch_id: str
    file_name: str
    size: int
    sha256: str | None
    outcome: str
    reason: str | None
    document_id: str | None
    status: str | None
    review_status: str | None = None
    uploaded_by: str
    received_at: str


class SubmissionHistory(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[SubmissionHistoryItem]


class TrashItem(BaseModel):
    id: str
    item_type: str
    file_name: str | None = None
    batch_id: str | None = None
    size: int | None = None
    reason: str | None = None
    deleted_by: str
    deleted_at: str
    received_at: str | None = None
    user_id: str | None = None
    display_name: str | None = None
    email: str | None = None


class TrashList(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[TrashItem]


class ExtractionRunOut(BaseModel):
    id: str
    job_id: str | None
    extractor_name: str
    extractor_version: str | None
    status: str
    started_at: str
    finished_at: str | None
    error_code: str | None
    metadata: dict | None


class ExtractedFieldOut(BaseModel):
    id: str
    field_name: str
    raw_value: str | None
    normalized_value: str | None
    confidence: float | None
    source_anchor: dict | None
    field_status: str
    extraction_method: str


class FieldValidationOut(BaseModel):
    id: str
    extracted_field_id: str
    rule_code: str
    status: str
    message: str | None
    expected_value: str | None
    actual_value: str | None
    created_at: str


class DocumentValidationOut(BaseModel):
    id: str
    validation_scope: str
    rule_code: str
    status: str
    message: str | None
    details: dict | None
    created_at: str


class DocumentExtractionOut(BaseModel):
    document_id: str
    run: ExtractionRunOut | None
    fields: list[ExtractedFieldOut]
    field_validations: list[FieldValidationOut]
    document_validations: list[DocumentValidationOut]


class TaxEntityIn(BaseModel):
    tax_id: str
    legal_name: str

    @field_validator("tax_id")
    @classmethod
    def validate_tax_id(cls, value: str) -> str:
        return normalize_tax_id(value)
    address: str | None = None
    representative_name: str | None = None


class TaxEntityOut(BaseModel):
    id: str
    client_id: str
    tax_id: str
    legal_name: str
    address: str | None = None
    representative_name: str | None = None
    is_active: bool


class JobErrorOut(BaseModel):
    """Lỗi của một lần thử; chỉ gồm mã và câu thông báo trong danh sách cho phép (SEC 04)."""

    code: str
    message: str
    retryable: bool


class JobOut(BaseModel):
    """Trạng thái một lần thử xử lý (G4T-68). Không trả locked_by, lease, input_sha256: đó là dữ liệu nội bộ."""

    job_id: str
    document_id: str
    job_type: str
    status: str
    display_status: str
    will_retry: bool
    attempt_no: int
    max_attempts: int
    retry_of_job_id: str | None
    correlation_id: str
    processor_version: str | None
    created_at: str
    next_attempt_at: str
    started_at: str | None
    finished_at: str | None
    duration_ms: int | None
    error: JobErrorOut | None


class JobList(BaseModel):
    document_id: str
    latest: JobOut | None
    items: list[JobOut]


class RetryPolicyOut(BaseModel):
    default_max_attempts: int
    backoff_base_seconds: int
    backoff_max_seconds: int
    default_lease_seconds: int
    retryable_errors: list[str]
    non_retryable_errors: list[str]


class DeadLetterListOut(BaseModel):
    total: int
    items: list[JobOut]


class StateEventOut(BaseModel):
    id: str
    from_state: str | None
    to_state: str
    actor: str
    reason: str
    at: str


class DocumentStatusOut(BaseModel):
    document_id: str
    status: str
    latest_job_status: str | None
    latest_error: JobErrorOut | None
    events: list[StateEventOut]
    

class IntegrityOut(BaseModel):
    document_id: str
    sha256: str
    integrity: str
    signature_status: str
    
