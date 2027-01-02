"""Mô hình dữ liệu tiếp nhận (DAT 01, một phần DAT 02).

Thiết kế: docs/G4T-10-thiet-ke-api-upload.md
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _id() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    name: Mapped[str] = mapped_column(String(255))
    tax_id: Mapped[str] = mapped_column(String(20))  # Giữ số 0 đầu.


class Engagement(Base):
    """Hồ sơ trong phạm vi một khách hàng."""

    __tablename__ = "engagements"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'closed')", name="ck_engagements_status"),
    )

    client_id: Mapped[str] = mapped_column(
        ForeignKey("clients.id"), primary_key=True
    )
    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    # G4T-106: vòng đời engagement. Engagement đã đóng không nhận batch / chứng từ mới.
    name: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    fiscal_year: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", server_default="active")
    created_by: Mapped[str | None] = mapped_column(String(128))  # None: engagement có trước G4T-106
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("CURRENT_TIMESTAMP"))
    updated_by: Mapped[str | None] = mapped_column(String(128))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[str | None] = mapped_column(String(128))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_reason: Mapped[str | None] = mapped_column(Text)


class UserEngagementRole(Base):
    """Phân công quyền theo đúng cặp khách hàng và hồ sơ."""

    __tablename__ = "user_engagement_roles"
    __table_args__ = (
        Index(
            "uq_engagement_role_active",
            "user_id",
            "client_id",
            "engagement_id",
            unique=True,
            sqlite_where=text("revoked_at IS NULL"),
            postgresql_where=text("revoked_at IS NULL"),
        ),
        ForeignKeyConstraint(
            ["client_id", "engagement_id"],
            ["engagements.client_id", "engagements.code"],
            name="fk_engagement_roles_engagement",
        ),
        CheckConstraint(
            "role IN ('requester', 'reviewer', 'engagement_manager')",
            name="ck_engagement_roles_role",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    client_id: Mapped[str] = mapped_column(String(36), nullable=False)
    engagement_id: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    granted_by: Mapped[str] = mapped_column(String(128))
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSystemRole(Base):
    """System-wide grants for administrative operations."""

    __tablename__ = "user_system_roles"
    __table_args__ = (
        CheckConstraint("role = 'administrator'", name="ck_system_roles_role"),
        Index(
            "uq_system_role_active", "user_id", "role", unique=True,
            sqlite_where=text("revoked_at IS NULL"),
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    granted_by: Mapped[str] = mapped_column(String(128))
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
class UserCredential(Base):
    """Thông tin đăng nhập nội bộ, tách biệt với bảng phân quyền."""

    __tablename__ = "user_credentials"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)

    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )

    failed_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    password_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )

    must_change_password: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, nullable=False
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now, nullable=False
    )

class UserAccount(Base):
    """Application account profile; business permissions are assigned per engagement."""

    __tablename__ = "user_accounts"
    __table_args__ = (
        Index(
            "uq_user_accounts_email",
            "email",
            unique=True,
            sqlite_where=text("email IS NOT NULL"),
            postgresql_where=text("email IS NOT NULL"),
        ),
        Index(
            "ix_user_accounts_deleted_at_deleted_by",
            "deleted_at",
            "deleted_by",
        ),
    )

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(320))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    oidc_invalid_before: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[str | None] = mapped_column(String(128))
    deleted_was_active: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class GoogleSheetsConnection(Base):
    __tablename__ = "google_sheets_connections"
    user_id: Mapped[str] = mapped_column(ForeignKey("user_accounts.user_id", ondelete="CASCADE"), primary_key=True)
    google_sub: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    encrypted_refresh: Mapped[str] = mapped_column(Text, nullable=False)


class PasswordResetRequest(Base):
    __tablename__ = "password_reset_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'denied', 'completed', 'expired', 'notification_failed')",
            name="ck_password_reset_requests_status",
        ),
        CheckConstraint(
            "token_attempts >= 0 AND token_attempts <= 5",
            name="ck_password_reset_requests_token_attempts",
        ),
        Index("ix_password_reset_requests_status_requested", "status", "requested_at"),
        Index("ix_password_reset_requests_user_requested", "user_id", "requested_at"),
        Index("ix_password_reset_requests_ip_requested", "request_ip_hash", "requested_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("user_accounts.user_id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    request_ip_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(128))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    token_hash: Mapped[str | None] = mapped_column(String(64))
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    token_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SystemNotification(Base):
    __tablename__ = "system_notifications"
    __table_args__ = (
        Index(
            "ix_system_notifications_recipient_read_created",
            "recipient_user_id",
            "read_at",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    recipient_user_id: Mapped[str] = mapped_column(
        ForeignKey("user_accounts.user_id", ondelete="CASCADE"), nullable=False
    )
    notification_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Batch(Base):
    __tablename__ = "batches"
    __table_args__ = (
        UniqueConstraint(
            "id", "client_id",
            name="uq_batches_id_client",
        ),
        UniqueConstraint(
            "id", "client_id", "entity_id",
            name="uq_batches_id_client_entity",
        ),
        ForeignKeyConstraint(
            ["entity_id", "client_id"],
            ["tax_entities.id", "tax_entities.client_id"],
            name="fk_batches_entity_client",
        ),
        ForeignKeyConstraint(  # G4T-94: lô phải thuộc engagement đã đăng ký
            ["client_id", "engagement_id"],
            ["engagements.client_id", "engagements.code"],
            name="fk_batches_engagement",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    client_id: Mapped[str] = mapped_column(
        ForeignKey("clients.id"), nullable=False, index=True
    )
    entity_id: Mapped[str | None] = mapped_column(String(36), index=True)
    engagement_id: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )


class Document(Base):
    """Một file gốc duy nhất trong phạm vi một khách hàng."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint(
            "client_id", "entity_id", "sha256",
            name="uq_documents_client_entity_sha256",
        ),
        UniqueConstraint(
            "id", "client_id",
            name="uq_documents_id_client",
        ),
        UniqueConstraint(
            "id", "client_id", "entity_id",
            name="uq_documents_id_client_entity",
       ),

        ForeignKeyConstraint(
            ["entity_id", "client_id"],
            ["tax_entities.id", "tax_entities.client_id"],
            name="fk_documents_entity_client",
        ),
        ForeignKeyConstraint(
            ["batch_id", "client_id", "entity_id"],
            ["batches.id", "batches.client_id", "batches.entity_id"],
            name="fk_documents_batch_client_entity",
        ),
        ForeignKeyConstraint(
            ["batch_id", "client_id"],
            ["batches.id", "batches.client_id"],
            name="fk_documents_batch_client",
        ),
        Index("ix_documents_status", "status"),
        # G4T-98: workflow review tách khỏi `status` của pipeline (G4T-5); NULL = chưa có quyết định / chưa vào queue
        CheckConstraint(
            "triage_decision IS NULL OR triage_decision IN "
            "('ACCEPT', 'DUPLICATE', 'INVALID', 'IRRELEVANT', 'NEEDS_RESUBMISSION')",
            name="ck_documents_triage_decision",
        ),
        CheckConstraint(
            "review_queue IS NULL OR review_queue IN ('READY_FOR_REVIEW', 'NEEDS_CORRECTION', 'PROCESSING_ERROR')",
            name="ck_documents_review_queue",
        ),
        CheckConstraint(
            "review_status IS NULL OR review_status IN ('IN_REVIEW', 'DONE', 'WAITING_MANAGER_APPROVAL', "
            "'NEEDS_RESUBMISSION', 'PROCESSING_RETRY', 'MANUAL_INVESTIGATION', 'APPROVED', 'RETURNED', "
            "'SUPERSEDED')",
            name="ck_documents_review_status",
        ),
        Index("ix_documents_review_queue", "review_queue"),
        Index("ix_documents_review_status", "review_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    client_id: Mapped[str] = mapped_column(
        ForeignKey("clients.id"), nullable=False, index=True
    )
    entity_id: Mapped[str | None] = mapped_column(String(36), index=True)
    batch_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    original_name: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(128))
    size: Mapped[int]
    page_count: Mapped[int | None]
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(32))
    uploaded_by: Mapped[str] = mapped_column(String(128))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    # G4T-98: quyết định tiếp nhận của Requester và vị trí trong workflow review
    triage_decision: Mapped[str | None] = mapped_column(String(24))
    triage_reason: Mapped[str | None] = mapped_column(Text)
    triage_by: Mapped[str | None] = mapped_column(String(128))
    triage_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_queue: Mapped[str | None] = mapped_column(String(24))
    review_status: Mapped[str | None] = mapped_column(String(32))
    # G4T-105: Requester thay hồ sơ bị trả bằng file mới; hồ sơ cũ SUPERSEDED, trỏ tới hồ sơ thay thế
    superseded_by: Mapped[str | None] = mapped_column(String(36))
    # G4T-103: các trường Requester đánh dấu sai lúc tiếp nhận [{field_name, reason}], để Reviewer thấy theo từng trường
    # Lưu dạng chuỗi JSON (Text): cột json của PostgreSQL không so sánh được nên làm hỏng SELECT DISTINCT documents.
    triage_field_issues: Mapped[str | None] = mapped_column(Text)


class Submission(Base):
    """Mỗi lần gửi là một bản ghi, kể cả file bị từ chối hoặc gửi trùng."""

    __tablename__ = "submissions"
    __table_args__ = (
        UniqueConstraint(
            "client_id", "idempotency_key",
            name="uq_submissions_client_key",
        ),
        ForeignKeyConstraint(
            ["entity_id", "client_id"],
            ["tax_entities.id", "tax_entities.client_id"],
            name="fk_submissions_entity_client",
        ),
        ForeignKeyConstraint(
            ["batch_id", "client_id"],
            ["batches.id", "batches.client_id"],
            name="fk_submissions_batch_client",
        ),
        ForeignKeyConstraint(
            ["batch_id", "client_id", "entity_id"],
            ["batches.id", "batches.client_id", "batches.entity_id"],
            name="fk_submissions_batch_client_entity",
        ),
        ForeignKeyConstraint(
            ["document_id", "client_id"],
            ["documents.id", "documents.client_id"],
            name="fk_submissions_document_client",
        ),
        ForeignKeyConstraint(
            ["document_id", "client_id", "entity_id"],
            ["documents.id", "documents.client_id", "documents.entity_id"],
            name="fk_submissions_document_client_entity",
        ),
        Index("ix_submissions_deleted_at_deleted_by", "deleted_at", "deleted_by"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    client_id: Mapped[str] = mapped_column(
        ForeignKey("clients.id"), nullable=False, index=True
    )
    entity_id: Mapped[str | None] = mapped_column(String(36), index=True)
    batch_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    document_id: Mapped[str | None] = mapped_column(String(36), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    file_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str | None] = mapped_column(String(64))
    size: Mapped[int]
    channel: Mapped[str] = mapped_column(String(32), default="browser")
    actor: Mapped[str] = mapped_column(String(128))
    outcome: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(String(64))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[str | None] = mapped_column(String(128))


class StateEvent(Base):
    __tablename__ = "state_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    from_state: Mapped[str | None] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(128))
    reason: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ProcessingJob(Base):
    """Một lần thử xử lý nền cho một tài liệu."""

    __tablename__ = "processing_jobs"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "job_type", "attempt_no",
            name="uq_jobs_document_type_attempt",
        ),
        ForeignKeyConstraint(
            ["document_id", "client_id"],
            ["documents.id", "documents.client_id"],
            name="fk_processing_jobs_document_client",
        ),
        ForeignKeyConstraint(
            ["document_id", "client_id", "entity_id"],
            ["documents.id", "documents.client_id", "documents.entity_id"],
            name="fk_processing_jobs_document_client_entity",
        ),
        ForeignKeyConstraint(
            ["entity_id", "client_id"],
            ["tax_entities.id", "tax_entities.client_id"],
            name="fk_processing_jobs_entity_client",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'dead_letter')",
            name="ck_jobs_status",
        ),
        CheckConstraint(
            "attempt_no >= 1 AND attempt_no <= max_attempts",
            name="ck_jobs_attempt_range",
        ),
        Index("ix_jobs_status_next_attempt", "status", "next_attempt_at"),
        Index(
            "uq_jobs_one_active",
            "document_id",
            "job_type",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
            sqlite_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    client_id: Mapped[str] = mapped_column(
        ForeignKey("clients.id"), nullable=False, index=True
    )
    entity_id: Mapped[str | None] = mapped_column(String(36), index=True)
    document_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    attempt_no: Mapped[int] = mapped_column(Integer)
    max_attempts: Mapped[int] = mapped_column(Integer)
    retry_of_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("processing_jobs.id")
    )
    correlation_id: Mapped[str] = mapped_column(String(64), index=True)
    input_sha256: Mapped[str] = mapped_column(String(64))
    processor_version: Mapped[str | None] = mapped_column(String(64))
    locked_by: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(String(300))
    error_retryable: Mapped[bool | None] = mapped_column(Boolean)


# Register downstream tax-domain models in shared SQLAlchemy metadata.
from . import domain_models as _domain_models  # noqa: E402,F401