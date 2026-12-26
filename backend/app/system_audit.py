"""Metadata-only audit for actions that have no tenant; never copy passwords or profile text."""
from uuid import uuid4

from .audit import log_audit
from .domain_models import SystemAuditLog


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
