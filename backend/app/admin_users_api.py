"""G4T-107 user lifecycle. Enterprise role policy stays in authz.py."""
import os
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Response
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import func, select, union
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .audit import add_audit, log_audit
from .auth import User, current_user
from .authz import ENGAGEMENT_ROLES, ROLE_PERMISSIONS, SYSTEM_PERMISSIONS, USER_MANAGE, require_system
from .db import get_db
from .domain_models import SystemAuditLog
from .errors import ApiError
from .models import Engagement, UserAccount, UserCredential, UserEngagementRole, UserSystemRole
from .passwords import hash_password
from .system_audit import add_system_audit, commit_system_audit


class SafeAdminRoute(APIRoute):
    """Validation responses never reflect submitted passwords or unknown payload values."""
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            try:
                return await original(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"error_code": "invalid_account",
                                                             "message": "Thông tin tài khoản không hợp lệ."})
        return handler


class AccountValidationError(BaseModel):
    error_code: str
    message: str


router = APIRouter(prefix="/admin", tags=["admin"], route_class=SafeAdminRoute,
                   responses={422: {"model": AccountValidationError}})
USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}\Z")


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1, max_length=128)
    display_name: str | None = Field(default=None, max_length=255)
    password: SecretStr | None = None
    # Null creates an unassigned account for later operator or engagement provisioning.
    role: str | None = None
    client_id: str | None = None
    engagement_id: str | None = None


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, max_length=255)


class UserStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_active: bool = Field(strict=True)


class AccountRoleOut(BaseModel):
    id: int
    client_id: str
    engagement_id: str
    role: str
    permissions: list[str]


class AdminUserOut(BaseModel):
    user_id: str
    display_name: str | None
    is_active: bool
    login_type: str
    system_roles: list[str]
    system_permissions: list[str]
    engagement_roles: list[AccountRoleOut]


class AdminUsersOut(BaseModel):
    items: list[AdminUserOut]
    total: int
    auth_mode: str
    role_permissions: dict[str, list[str]]
    system_role_permissions: dict[str, list[str]]


class SystemAuditOut(BaseModel):
    id: str
    actor: str
    target_user_id: str
    action: str
    outcome: str
    correlation_id: str
    details: dict
    created_at: datetime


def _known_ids():
    return union(select(UserAccount.user_id), select(UserCredential.user_id),
                 select(UserEngagementRole.user_id), select(UserSystemRole.user_id)).subquery()


def _known(db, uid):
    ids = _known_ids()
    return db.scalar(select(ids.c.user_id).where(ids.c.user_id == uid)) is not None


def _deny(db, actor, target, action, code):
    db.rollback()
    exc = ApiError(code)
    # Do not persist attacker-supplied unknown usernames or request fields.
    exc.correlation_id = commit_system_audit(db, actor=actor, target=target,
        action=action, outcome="denied" if code in ("forbidden", "system_role_operator_only") else "rejected",
        error_code=code)
    raise exc


def _require(db, user, action):
    try:
        require_system(user, USER_MANAGE)
    except ApiError:
        _deny(db, user.name, "-", action, "forbidden")


def _account_json(uid, account, credential, roles, system_roles):
    active = (account is None or account.is_active) and (credential is None or credential.is_active)
    return dict(user_id=uid, display_name=account.display_name if account else None,
                is_active=active, login_type="password" if credential else "external_or_unprovisioned",
                system_roles=system_roles, system_permissions=sorted({p for r in system_roles for p in SYSTEM_PERMISSIONS.get(r, ())}),
                engagement_roles=[dict(id=r.id, client_id=r.client_id, engagement_id=r.engagement_id,
                                       role=r.role, permissions=sorted(ROLE_PERMISSIONS.get(r.role, ()))) for r in roles])


def _output(db, uid):
    roles = db.scalars(select(UserEngagementRole).where(UserEngagementRole.user_id == uid,
              UserEngagementRole.revoked_at.is_(None)).order_by(UserEngagementRole.id)).all()
    system = db.scalars(select(UserSystemRole.role).where(UserSystemRole.user_id == uid,
              UserSystemRole.revoked_at.is_(None))).all()
    return _account_json(uid, db.get(UserAccount, uid), db.get(UserCredential, uid), roles, system)


@router.get("/users", response_model=AdminUsersOut)
def list_users(db: Session = Depends(get_db), user: User = Depends(current_user),
               limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
    require_system(user, USER_MANAGE)
    ids = _known_ids()
    total = db.scalar(select(func.count()).select_from(ids))
    selected = db.scalars(select(ids.c.user_id).order_by(ids.c.user_id).limit(limit).offset(offset)).all()
    return {"items": [_output(db, uid) for uid in selected], "total": total,
            "auth_mode": "oidc" if os.getenv("AUTH_JWKS_URL") else "password",
            "role_permissions": {r: sorted(p) for r, p in ROLE_PERMISSIONS.items()},
            "system_role_permissions": {r: sorted(p) for r, p in SYSTEM_PERMISSIONS.items()}}


@router.post("/users", status_code=201, response_model=AdminUserOut)
def create_user(body: UserCreate, response: Response, db: Session = Depends(get_db), user: User = Depends(current_user)):
    action = "user_created"
    _require(db, user, action)
    uid = body.user_id.strip()
    if not USERNAME.fullmatch(uid) or uid != body.user_id:
        _deny(db, user.name, "-", action, "invalid_account")
    if _known(db, uid):
        _deny(db, user.name, uid, action, "user_exists")
    if body.role == "administrator":
        _deny(db, user.name, "-", action, "system_role_operator_only")
    if body.role is not None:
        if body.role not in ENGAGEMENT_ROLES or not body.client_id or not body.engagement_id:
            _deny(db, user.name, "-", action, "invalid_account")
        if db.get(Engagement, (body.client_id, body.engagement_id)) is None:
            _deny(db, user.name, "-", action, "not_found")
    elif body.client_id is not None or body.engagement_id is not None:
        _deny(db, user.name, "-", action, "invalid_account")
    oidc = bool(os.getenv("AUTH_JWKS_URL"))
    if oidc and body.password is not None:
        _deny(db, user.name, "-", action, "invalid_account")
    hashed = None
    if not oidc:
        try:
            hashed = hash_password(body.password.get_secret_value() if body.password else "")
        except ValueError:
            _deny(db, user.name, "-", action, "invalid_account")
    db.add(UserAccount(user_id=uid, display_name=(body.display_name or "").strip() or None))
    if hashed:
        db.add(UserCredential(user_id=uid, password_hash=hashed))
    try:
        db.flush()
        cid = add_system_audit(db, actor=user.name, target=uid, action=action,
                               login_type="oidc" if oidc else "password")
        if body.role is not None:
            grant = UserEngagementRole(user_id=uid, client_id=body.client_id,
                      engagement_id=body.engagement_id, role=body.role, granted_by=user.name)
            db.add(grant)
            db.flush()
            add_audit(db, client_id=grant.client_id, entity_type="user_engagement_role",
                      entity_id=str(grant.id), action="role_granted", actor=user.name,
                      correlation_id=cid, data={"user_id": uid, "engagement_id": grant.engagement_id,
                                               "role": grant.role, "active": True})
        db.commit()
    except IntegrityError:
        _deny(db, user.name, "-", action, "user_exists")
    response.headers["X-Correlation-ID"] = cid
    log_audit(action=action, outcome="success", entity_type="user_account", entity_id="-", correlation_id=cid)
    return _output(db, uid)


def _profile(db, uid):
    account = db.get(UserAccount, uid, with_for_update=True)
    if account is None:
        # Legacy users may have no profile. Initialize atomically under concurrent updates.
        if db.get_bind().dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        db.execute(insert(UserAccount).values(user_id=uid).on_conflict_do_nothing(
            index_elements=[UserAccount.user_id]))
        account = db.get(UserAccount, uid, with_for_update=True)
    return account


@router.patch("/users/{user_id}", response_model=AdminUserOut)
def update_user(user_id: str, body: UserUpdate, response: Response, db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    action = "user_updated"
    _require(db, user, action)
    if not _known(db, user_id):
        _deny(db, user.name, "-", action, "not_found")
    if not body.model_fields_set:
        _deny(db, user.name, user_id, action, "invalid_account")
    account = _profile(db, user_id)
    account.display_name = (body.display_name or "").strip() or None
    cid = commit_system_audit(db, actor=user.name, target=user_id, action=action,
                              changed_fields=["display_name"])
    response.headers["X-Correlation-ID"] = cid
    return _output(db, user_id)


@router.patch("/users/{user_id}/status", response_model=AdminUserOut)
def change_status(user_id: str, body: UserStatus, response: Response, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    action = "user_unlocked" if body.is_active else "user_locked"
    _require(db, user, action)
    if not _known(db, user_id):
        _deny(db, user.name, "-", action, "not_found")
    if user_id == user.name:
        _deny(db, user.name, user_id, action, "forbidden")
    # Admin-to-admin account disable requires operator revocation first: prevents administrative lockout.
    if not body.is_active and db.scalar(select(UserSystemRole.id).where(
        UserSystemRole.user_id == user_id, UserSystemRole.revoked_at.is_(None))) is not None:
        _deny(db, user.name, user_id, action, "system_role_operator_only")
    account = _profile(db, user_id)
    credential = db.get(UserCredential, user_id, with_for_update=True)
    was_active = account.is_active and (credential is None or credential.is_active)
    # Explicit unlock also clears the local failed-password throttle, if present.
    account.is_active = body.is_active
    account.token_version += 1
    account.oidc_invalid_before = int(datetime.now(timezone.utc).timestamp())
    if credential:
        credential.is_active = body.is_active
        if body.is_active:
            credential.failed_attempts = 0
            credential.locked_until = None
    cid = commit_system_audit(db, actor=user.name, target=user_id, action=action,
                              previous_active=was_active, is_active=body.is_active)
    response.headers["X-Correlation-ID"] = cid
    return _output(db, user_id)


@router.get("/system-audit", response_model=list[SystemAuditOut])
def list_system_audit(db: Session = Depends(get_db), user: User = Depends(current_user),
                      limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)):
    require_system(user, USER_MANAGE)
    rows = db.scalars(select(SystemAuditLog).order_by(SystemAuditLog.created_at.desc(), SystemAuditLog.id)
                      .limit(limit).offset(offset)).all()
    return [dict(id=r.id, actor=r.actor, target_user_id=r.target_user_id, action=r.action,
                 outcome=r.outcome, correlation_id=r.correlation_id, details=r.details,
                 created_at=r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)) for r in rows]
