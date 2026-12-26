from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import DateTime, String, JSON, Index
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


def now():
    return datetime.now(timezone.utc)


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(
        String(100), primary_key=True
    )
    value: Mapped[object] = mapped_column(
        JSON, nullable=False
    )
    updated_by: Mapped[str] = mapped_column(
        String(128), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now, nullable=False
    )


class SystemSettingAuditLog(Base):
    __tablename__ = "system_setting_audit_logs"

    __table_args__ = (
        Index("ix_system_setting_audit_created", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True,
        default=lambda: str(uuid4())
    )
    setting_key: Mapped[str] = mapped_column(
        String(100), nullable=False
    )
    old_value: Mapped[object | None] = mapped_column(
        JSON, nullable=True
    )
    new_value: Mapped[object] = mapped_column(
        JSON, nullable=False
    )
    actor: Mapped[str] = mapped_column(
        String(128), nullable=False
    )
    correlation_id: Mapped[str] = mapped_column(
        String(64), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now, nullable=False
    )
