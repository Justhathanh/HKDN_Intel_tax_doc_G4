"""Internal G4T-115 metadata projection, not raw audit access.

Read-only; does not replace or change any audit writer. The eventual API must
enforce its agreed access policy. Operational logs not persisted in the DB
are not represented here.
"""
import re
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import String, cast, func, literal, select, union_all
from sqlalchemy.orm import Session

from .auth import User
from .authz import CLIENT_LIST_ALL, require_system
from .domain_models import AuditLog, SystemAuditLog
from .settings_registry import SETTING_SPECS
from .system_settings import SystemSettingAuditLog

_OUTCOMES = frozenset({
    "success", "failure", "denied", "conflict", "accepted", "duplicate",
    "rejected", "received", "quarantined",
})
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:@-]{0,127}")
_JWT_LIKE = re.compile(r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _identifier(value):
    # Only identity metadata is eligible for output, not arbitrary free text.
    if isinstance(value, str) and _IDENTIFIER.fullmatch(value) and not _JWT_LIKE.fullmatch(value):
        return value
    return None


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def _code(value):
    return value if isinstance(value, str) and _CODE.fullmatch(value) else "unknown"


def _projection():
    tenant = select(
        literal("tenant").label("source"), AuditLog.id.label("id"),
        AuditLog.created_at.label("created_at"), AuditLog.actor.label("actor"),
        AuditLog.action.label("action"), AuditLog.entity_type.label("object_type"),
        cast(AuditLog.entity_id, String(128)).label("object_id"),
        AuditLog.client_id.label("client_id"), AuditLog.correlation_id.label("correlation_id"),
        AuditLog.after_data["outcome"].as_string().label("outcome"),
    )
    account = select(
        literal("account"), SystemAuditLog.id, SystemAuditLog.created_at,
        SystemAuditLog.actor, SystemAuditLog.action, literal("user_account"),
        SystemAuditLog.target_user_id, cast(literal(None), String(36)),
        SystemAuditLog.correlation_id, SystemAuditLog.outcome,
    )
    setting = select(
        literal("setting"), SystemSettingAuditLog.id, SystemSettingAuditLog.created_at,
        SystemSettingAuditLog.actor, literal("system_setting_updated"), literal("system_setting"),
        SystemSettingAuditLog.setting_key, cast(literal(None), String(36)),
        SystemSettingAuditLog.correlation_id, literal("success"),
    )
    return union_all(tenant, account, setting).subquery()


def admin_audit_page(
    db: Session, user: User, *,
    actor: str | None = None, action: str | None = None,
    object_type: str | None = None, object_id: str | None = None,
    start: datetime | None = None, end: datetime | None = None,
    limit: int = 50, offset: int = 0,
) -> dict:
    """Literal case-insensitive actor/object substring filters; exact action/type.

    UTC timestamps; inclusive start, exclusive end. Offset pagination has a
    stable tie-break for a static result set. New concurrent audit events can
    shift pages, so this is not an immutable export or forensic snapshot.
    """
    require_system(user, CLIENT_LIST_ALL)
    if not 1 <= limit <= 200 or not 0 <= offset <= 100_000:
        raise ValueError("invalid_pagination")
    for value, maximum in ((actor, 128), (action, 64), (object_type, 64), (object_id, 128)):
        if value is not None and (not value.strip() or len(value) > maximum):
            raise ValueError("invalid_audit_filter")
    if start is not None and end is not None and _utc(start) >= _utc(end):
        raise ValueError("invalid_time_range")

    rows = _projection()
    conditions = []
    if actor is not None:
        conditions.append(rows.c.actor.icontains(actor, autoescape=True))
    if object_id is not None:
        conditions.append(rows.c.object_id.icontains(object_id, autoescape=True))
    if action is not None:
        conditions.append(rows.c.action == action)
    if object_type is not None:
        conditions.append(rows.c.object_type == object_type)
    if start is not None:
        conditions.append(rows.c.created_at >= _utc(start))
    if end is not None:
        conditions.append(rows.c.created_at < _utc(end))

    total = db.scalar(select(func.count()).select_from(rows).where(*conditions)) or 0
    items = []
    for row in db.execute(
        select(rows).where(*conditions)
        .order_by(rows.c.created_at.desc(), rows.c.source, rows.c.id.desc())
        .limit(limit).offset(offset)
    ).mappings():
        outcome = row["outcome"]
        obj = _identifier(row["object_id"])
        if row["source"] == "setting" and obj not in SETTING_SPECS:
            obj = None
        items.append({
            "source": row["source"],
            "id": _uuid(row["id"]),
            "created_at": _utc(row["created_at"]).isoformat(),
            "actor": _identifier(row["actor"]),
            "action": _code(row["action"]),
            "object_type": _code(row["object_type"]),
            "object_id": obj,
            "client_id": _identifier(row["client_id"]),
            "correlation_id": _uuid(row["correlation_id"]),
            "outcome": outcome if isinstance(outcome, str) and outcome in _OUTCOMES else "unknown",
        })
    return {"items": items, "total": int(total), "limit": limit, "offset": offset,
            "timezone": "UTC", "coverage": "persisted_audit_metadata_only"}
