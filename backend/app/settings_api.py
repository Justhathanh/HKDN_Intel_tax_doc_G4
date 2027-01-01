from uuid import uuid4
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .auth import User, current_user
from .authz import require_system, CLIENT_LIST_ALL
from .db import get_db
from .audit import log_audit
from .system_audit import notify_active_admins
from .system_settings import (
    SystemSetting,
    SystemSettingAuditLog,
    now,
)
from .settings_registry import (
    SETTING_SPECS,
    APPROVED_SETTINGS,
    validate_setting,
    validate_configuration,
)

router = APIRouter(prefix="/admin/settings", tags=["System Settings"])


class SettingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Any


def current_values(db):
    values = {
        key: spec["default"]
        for key, spec in SETTING_SPECS.items()
    }

    rows = db.scalars(select(SystemSetting)).all()

    for row in rows:
        if row.key in APPROVED_SETTINGS:
            values[row.key] = row.value

    return values


@router.get("")
def list_settings(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, CLIENT_LIST_ALL)

    values = current_values(db)

    return {
        "settings": [
            {
                "key": key,
                "value": values[key],
                "default": spec["default"],
                "type": spec["type"],
                "min": spec["min"],
                "max": spec["max"],
                "editable": key in APPROVED_SETTINGS,
            }
            for key, spec in SETTING_SPECS.items()
        ],
        "runtime_integration": False,
        "approval_required": True,
    }


@router.get("/audit")
def settings_audit(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, CLIENT_LIST_ALL)

    rows = db.scalars(
        select(SystemSettingAuditLog)
        .order_by(SystemSettingAuditLog.created_at.desc())
        .limit(100)
    ).all()

    return [
        {
            "key": row.setting_key,
            "old_value": row.old_value,
            "new_value": row.new_value,
            "actor": row.actor,
            "correlation_id": row.correlation_id,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.patch("/{key}")
def update_setting(
    key: str,
    body: SettingUpdate,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, CLIENT_LIST_ALL)

    if key not in SETTING_SPECS:
        raise HTTPException(404, "Unknown system setting")

    if key not in APPROVED_SETTINGS:
        raise HTTPException(403, "Setting requires PO approval")

    try:
        value = validate_setting(key, body.value)

        if db.get_bind().dialect.name == "postgresql":
            db.execute(text(
                "SELECT pg_advisory_xact_lock(108)"
            ))

        values = current_values(db)
        old_value = values[key]
        values[key] = value

        validate_configuration(values)

    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    if old_value == value:
        return {"key": key, "value": value, "changed": False}

    cid = str(uuid4())
    timestamp = now()

    row = db.get(SystemSetting, key)

    if row is None:
        row = SystemSetting(key=key)
        db.add(row)

    row.value = value
    row.updated_by = user.name
    row.updated_at = timestamp

    db.add(SystemSettingAuditLog(
        setting_key=key,
        old_value=old_value,
        new_value=value,
        actor=user.name,
        correlation_id=cid,
        created_at=timestamp,
    ))
    notify_active_admins(
        db,
        notification_type="system_setting_updated",
        title="Đã cập nhật cài đặt hệ thống",
        message=f"Cài đặt {key} đã được cập nhật.",
    )

    db.commit()

    log_audit(
        action="system_setting_updated",
        outcome="success",
        entity_type="system_setting",
        entity_id=key,
        correlation_id=cid,
    )

    response.headers["X-Correlation-ID"] = cid

    return {
        "key": key,
        "value": value,
        "changed": True,
        "correlation_id": cid,
    }
