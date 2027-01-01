"""Metadata-only audit for actions that have no tenant; never copy passwords or profile text."""
from uuid import uuid4

from sqlalchemy import select

from .audit import log_audit
from .domain_models import SystemAuditLog
from .models import SystemNotification, UserAccount, UserSystemRole


def add_system_audit(db, *, actor, target, action, outcome="success", **details):
    cid = str(uuid4())
    db.add(SystemAuditLog(actor=actor, target_user_id=target, action=action,
                          outcome=outcome, correlation_id=cid, details=details))
    return cid


def commit_system_audit(db, *, actor, target, action, outcome="success", **details):
    cid = add_system_audit(db, actor=actor, target=target, action=action,
                           outcome=outcome, **details)
    db.commit()
    # Use correlation only, not username/profile, in operational logs.
    log_audit(action=action, outcome=outcome, entity_type="user_account",
              entity_id="-", correlation_id=cid)
    return cid


def notify_active_admins(db, *, notification_type, title, message):
    with db.no_autoflush:
        admin_ids = db.scalars(
            select(UserAccount.user_id)
            .join(UserSystemRole, UserSystemRole.user_id == UserAccount.user_id)
            .where(
                UserSystemRole.role == "administrator",
                UserSystemRole.revoked_at.is_(None),
                UserAccount.is_active.is_(True),
            )
            .distinct()
        ).all()
    for admin_id in admin_ids:
        db.add(SystemNotification(
            recipient_user_id=admin_id,
            notification_type=notification_type,
            title=title,
            message=message,
        ))
