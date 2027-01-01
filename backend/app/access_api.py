"""API xác thực, thông tin người dùng và quản trị phân quyền (G4T-94).

- `GET /auth/config`: frontend hỏi cách đăng nhập: `oidc` (Keycloak: tên đăng nhập + mật khẩu + MFA) hay `dev`.
- `POST /auth/dev-token`: chỉ bật khi `AUTH_DEV_LOGIN=1` và chưa dùng Keycloak; tắt thì trả 404.
- `GET /me`: danh tính, role và quyền theo từng engagement để frontend ẩn/hiện menu. Frontend KHÔNG tự quyết
  quyền: backend vẫn kiểm lại ở từng API.
- `GET /clients`: administrator thấy mọi khách hàng; người khác chỉ thấy khách hàng/engagement được giao.
- `/admin/...`: administrator tạo engagement, cấp, cập nhật và thu hồi role trong engagement. Role administrator chỉ cấp
  bằng script `python -m scripts.grant_system_admin` (không có API tự nâng quyền).
"""
import os
from datetime import datetime, timedelta, timezone

from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .audit import add_audit, log_audit, reject_unrecorded, reject_with_audit
from .auth import User, current_user, dev_login_enabled, issue_dev_token, local_signing_configured
from .authz import (
    CLIENT_LIST_ALL,
    ENGAGEMENT_MANAGE,
    ENGAGEMENT_ROLES,
    ROLE_GRANT,
    ROLE_PERMISSIONS,
    client_ids_with_access,
    engagement_scopes,
    engagement_permissions,
    require_system,
    system_permissions,
)
from .db import get_db
from .errors import ApiError
from .models import (
    Client,
    Engagement,
    UserEngagementRole,
    UserSystemRole,
    UserCredential,
    UserAccount,
)
from .passwords import active_lock_until, hash_password, verify_password, verify_dummy_password
from .system_audit import notify_active_admins
router = APIRouter()
DEV_TOKEN_TTL_MINUTES = 60


class DevTokenIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)


class AuthConfigOut(BaseModel):
    mode: str = Field(description="oidc: đăng nhập qua Keycloak; password: POST /auth/login bằng tài khoản và mật khẩu; "
                               "none: chưa cấu hình khóa ký")
    issuer: str | None = None
    client_id: str | None = None
    audience: str | None = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int
    password_change_required: bool = False

class PasswordLoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=128)

class PasswordChangeIn(BaseModel):
    new_password: SecretStr = Field(min_length=12, max_length=128)

class EngagementAccessOut(BaseModel):
    client_id: str
    client_name: str
    engagement_id: str
    roles: list[str]
    permissions: list[str]


class MeOut(BaseModel):
    user_id: str
    display_name: str | None = None
    system_roles: list[str]
    system_permissions: list[str]
    engagements: list[EngagementAccessOut]


class EngagementOut(BaseModel):
    engagement_id: str
    my_roles: list[str]
    name: str | None = None
    status: str = "active"  # G4T-106: closed = không nhận lô / chứng từ mới


class ClientWithEngagementsOut(BaseModel):
    id: str
    name: str
    tax_id: str
    engagements: list[EngagementOut]


class EngagementIn(BaseModel):
    client_id: str
    code: str = Field(min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    fiscal_year: int | None = Field(default=None, ge=2000, le=2100)


class EngagementCreatedOut(BaseModel):
    client_id: str
    engagement_id: str


class GrantIn(BaseModel):
    model_config = {"extra": "forbid"}

    user_id: str = Field(min_length=1, max_length=128)
    client_id: str
    engagement_id: str
    role: str


class GrantUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    role: str = Field(min_length=1, max_length=32)


class GrantOut(BaseModel):
    id: int
    user_id: str
    client_id: str
    engagement_id: str
    role: str
    granted_by: str
    granted_at: str
    revoked_at: str | None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _grant_out(g: UserEngagementRole) -> GrantOut:
    return GrantOut(id=g.id, user_id=g.user_id, client_id=g.client_id, engagement_id=g.engagement_id, role=g.role,
                    granted_by=g.granted_by, granted_at=_iso(g.granted_at), revoked_at=_iso(g.revoked_at))


@router.get("/auth/config", response_model=AuthConfigOut, tags=["auth"])
def auth_config() -> AuthConfigOut:
    """Thông tin công khai để frontend biết cách đăng nhập (không chứa bí mật).

    oidc: Keycloak; password: POST /auth/login; none: chưa cấu hình khóa ký nên chưa đăng nhập được.
    """
    if os.getenv("AUTH_JWKS_URL"):
        return AuthConfigOut(
            mode="oidc",
            issuer=os.getenv("AUTH_ISSUER"),
            client_id=os.getenv("AUTH_OIDC_CLIENT_ID", "thtax-web"),
            audience=os.getenv("AUTH_AUDIENCE", "thtax-api"),
        )

    return AuthConfigOut(mode="password" if local_signing_configured() else "none")

@router.post("/auth/login", response_model=TokenOut, tags=["auth"])
def password_login(
    body: PasswordLoginIn,
    db: Session = Depends(get_db),
) -> TokenOut:
    """Đăng nhập nội bộ bằng username/password."""

    # Khi hệ thống chuyển sang OIDC, không cho phép dùng đồng thời local login.
    # Chưa có khóa ký hợp lệ thì cũng không cấp token (tránh lỗi 500 và khóa mẫu công khai).
    if os.getenv("AUTH_JWKS_URL") or not local_signing_configured():
        raise ApiError("not_found")

    username = body.username.strip()
    if not username:
        raise ApiError("invalid_credentials")

    credential = db.get(UserCredential, username)

    if credential is None:
        verify_dummy_password(body.password)
        raise ApiError("invalid_credentials")

    account = db.get(UserAccount, username)
    now = datetime.now(timezone.utc)

    locked_until = credential.locked_until
    if locked_until and locked_until.tzinfo is None:
        locked_until = locked_until.replace(tzinfo=timezone.utc)

    # Vẫn thực hiện kiểm tra hash để giảm khả năng suy đoán trạng thái account.
    password_ok = verify_password(body.password, credential.password_hash)

    if (
        not credential.is_active
        or (account is not None and not account.is_active)
        or (locked_until is not None and locked_until > now)
        or not password_ok
    ):
        if credential.is_active and not (
            locked_until is not None and locked_until > now
        ):
            credential.failed_attempts += 1

            if credential.failed_attempts >= 5:
                credential.failed_attempts = 0
                credential.locked_until = now + timedelta(minutes=15)

            db.commit()

        raise ApiError("invalid_credentials")

    has_system_role = db.scalar(
        select(UserSystemRole.id).where(
            UserSystemRole.user_id == username,
            UserSystemRole.revoked_at.is_(None),
        ).limit(1)
    ) is not None

    has_engagement_role = db.scalar(
        select(UserEngagementRole.id).where(
            UserEngagementRole.user_id == username,
            UserEngagementRole.revoked_at.is_(None),
        ).limit(1)
    ) is not None

    if not (has_system_role or has_engagement_role):
        raise ApiError("invalid_credentials")

    credential.failed_attempts = 0
    credential.locked_until = None
    credential.last_login_at = now
    db.commit()

    return TokenOut(
        access_token=issue_dev_token(
            username,
            DEV_TOKEN_TTL_MINUTES,
            token_version=account.token_version if account else 0,
            password_change_required=credential.must_change_password,
        ),
        expires_in=DEV_TOKEN_TTL_MINUTES * 60,
        password_change_required=credential.must_change_password,
    )

@router.post("/auth/password/change", response_model=TokenOut, tags=["auth"])
def change_temporary_password(
    body: PasswordChangeIn,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
) -> TokenOut:
    account = db.get(UserAccount, user.name, with_for_update=True)
    credential = db.get(UserCredential, user.name, with_for_update=True)
    if account is None or credential is None or not credential.is_active or not account.is_active:
        raise ApiError("unauthenticated")
    if not credential.must_change_password:
        raise ApiError("password_change_not_required")

    new_password = body.new_password.get_secret_value()
    if verify_password(new_password, credential.password_hash):
        raise ApiError("password_must_be_different")

    now = datetime.now(timezone.utc)
    credential.password_hash = hash_password(new_password)
    credential.must_change_password = False
    credential.failed_attempts = 0
    credential.locked_until = None
    credential.password_changed_at = now
    account.token_version += 1
    db.commit()

    return TokenOut(
        access_token=issue_dev_token(
            user.name,
            DEV_TOKEN_TTL_MINUTES,
            token_version=account.token_version,
        ),
        expires_in=DEV_TOKEN_TTL_MINUTES * 60,
    )

@router.post("/auth/dev-token", response_model=TokenOut, tags=["auth"])
def dev_token(
    body: DevTokenIn,
    db: Session = Depends(get_db),
) -> TokenOut:
    """Cấp token cho tài khoản được cho phép trong môi trường phát triển."""
    if not dev_login_enabled():
        raise ApiError("not_found")

    user_id = body.user_id.strip()
    if not user_id:
        raise ApiError("forbidden")

    allowed_users = {
        item.strip()
        for item in os.getenv("AUTH_DEV_USERS", "").split(",")
        if item.strip()
    }

    if user_id not in allowed_users:
        raise ApiError("forbidden")

    has_system_role = db.scalar(
        select(UserSystemRole.id).where(
            UserSystemRole.user_id == user_id,
            UserSystemRole.revoked_at.is_(None),
        ).limit(1)
    ) is not None

    has_engagement_role = db.scalar(
        select(UserEngagementRole.id).where(
            UserEngagementRole.user_id == user_id,
            UserEngagementRole.revoked_at.is_(None),
        ).limit(1)
    ) is not None

    if not (has_system_role or has_engagement_role):
        raise ApiError("forbidden")

    account = db.get(UserAccount, user_id)
    credential = db.get(UserCredential, user_id)
    if (account and not account.is_active) or (credential and not credential.is_active):
        raise ApiError("forbidden")
    return TokenOut(
        access_token=issue_dev_token(
            user_id,
            DEV_TOKEN_TTL_MINUTES,
            token_version=account.token_version if account else 0,
            password_change_required=credential.must_change_password if credential else False,
        ),
        expires_in=DEV_TOKEN_TTL_MINUTES * 60,
        password_change_required=credential.must_change_password if credential else False,
    )


@router.get("/me", response_model=MeOut, tags=["auth"])
def me(db: Session = Depends(get_db), user: User = Depends(current_user)) -> MeOut:
    account = db.get(UserAccount, user.name)
    scopes = engagement_scopes(db, user)
    names = dict(db.execute(select(Client.id, Client.name).where(
        Client.id.in_({client_id for client_id, _ in scopes}))).all()) if scopes else {}
    engagements = [
        EngagementAccessOut(
            client_id=c,
            client_name=names.get(c, ""),
            engagement_id=e,
            roles=sorted(user.engagement_roles.get((c, e), ()))
            if not user.is_admin else list(ROLE_PERMISSIONS),
                            permissions=sorted(engagement_permissions(user, c, e)))
        for c, e in sorted(scopes)
    ]
    return MeOut(user_id=user.name, display_name=account.display_name if account else None,
                 system_roles=sorted(user.system_roles),
                 system_permissions=sorted(system_permissions(user)), engagements=engagements)


@router.get("/clients", response_model=list[ClientWithEngagementsOut], tags=["clients"])
def list_clients(db: Session = Depends(get_db), user: User = Depends(current_user)):
    see_all = CLIENT_LIST_ALL in system_permissions(user)
    stmt = select(Client).order_by(Client.name)
    if not see_all:
        stmt = stmt.where(Client.id.in_(client_ids_with_access(user)))
    clients = db.scalars(stmt).all()
    eng_rows = db.execute(select(Engagement.client_id, Engagement.code, Engagement.name, Engagement.status).where(
        Engagement.client_id.in_([c.id for c in clients])).order_by(Engagement.code)).all() if clients else []
    out = []
    for client in clients:
        engagements = [
            EngagementOut(
                engagement_id=code,
                my_roles=sorted(user.engagement_roles.get((client.id, code), ()))
                if not user.is_admin else list(ROLE_PERMISSIONS),
                          name=name, status=status)
            for client_id, code, name, status in eng_rows
            if client_id == client.id and (see_all or (client.id, code) in user.engagement_roles)
        ]
        out.append(ClientWithEngagementsOut(id=client.id, name=client.name, tax_id=client.tax_id,
                                            engagements=engagements))
    return out


@router.post("/admin/engagements", status_code=201, response_model=EngagementCreatedOut, tags=["admin"])
def create_engagement(body: EngagementIn, response: Response, db: Session = Depends(get_db), user: User = Depends(current_user)):
    code = body.code.strip()
    entity_id = str(uuid5(NAMESPACE_URL, f"engagement/{body.client_id}/{code}"))
    audit = dict(client_id=body.client_id, entity_type="engagement", entity_id=entity_id,
                 action="engagement_created", actor=user.name, data={"engagement_id": code})
    try:
        require_system(user, ENGAGEMENT_MANAGE)
    except ApiError as exc:
        if db.get(Client, body.client_id) is None:
            reject_unrecorded(exc, action=audit["action"], entity_type=audit["entity_type"])
        reject_with_audit(db, exc, **audit)
    if db.get(Client, body.client_id) is None:
        raise ApiError("not_found")
    if db.get(Engagement, (body.client_id, code)) is not None:
        reject_with_audit(db, ApiError("engagement_exists"), **audit)
    db.add(Engagement(client_id=body.client_id, code=code, name=(body.name or "").strip() or None,
                      description=(body.description or "").strip() or None, fiscal_year=body.fiscal_year,
                      created_by=user.name))

    correlation_id = add_audit(db, **audit)
    client = db.get(Client, body.client_id)
    notify_active_admins(
        db,
        notification_type="engagement_created",
        title="Đã tạo hồ sơ dịch vụ",
        message=f"Đã tạo Engagement {code} cho khách hàng {client.name}.",
    )
    db.commit()
    log_audit(action="engagement_created", outcome="success", entity_type="engagement", entity_id=entity_id,
              correlation_id=correlation_id)
    response.headers["X-Correlation-ID"] = correlation_id
    return EngagementCreatedOut(client_id=body.client_id, engagement_id=code)


@router.get("/admin/engagement-roles", response_model=list[GrantOut], tags=["admin"])
def list_grants(client_id: str | None = None, include_revoked: bool = False,
                db: Session = Depends(get_db), user: User = Depends(current_user)):
    require_system(user, ROLE_GRANT)
    stmt = select(UserEngagementRole).order_by(UserEngagementRole.id)
    if client_id:
        stmt = stmt.where(UserEngagementRole.client_id == client_id)
    if not include_revoked:
        stmt = stmt.where(UserEngagementRole.revoked_at.is_(None))
    return [_grant_out(g) for g in db.scalars(stmt)]


def _role_change_data(user_id: str, engagement_id: str, role: str) -> dict:
    return {"user_id": user_id, "engagement_id": engagement_id, "role": role}


def _record_role_change(db: Session, grant: UserEngagementRole, actor: str, action: str) -> str:
    return add_audit(
        db, client_id=grant.client_id, entity_type="user_engagement_role", entity_id=str(grant.id),
        action=action, actor=actor,
        data={**_role_change_data(grant.user_id, grant.engagement_id, grant.role),
              "active": grant.revoked_at is None},
    )


def _log_role_change(grant_id: int, action: str, correlation_id: str) -> None:
    log_audit(action=action, outcome="success", entity_type="user_engagement_role", entity_id=str(grant_id),
              correlation_id=correlation_id)


@router.post("/admin/engagement-roles", status_code=201, response_model=GrantOut, tags=["admin"])
def grant_role(body: GrantIn, response: Response, db: Session = Depends(get_db), user: User = Depends(current_user)):
    user_id = body.user_id.strip()
    role = body.role
    audit_role = role
    data = _role_change_data(user_id, body.engagement_id, audit_role)
    audit = dict(
        client_id=body.client_id,
        entity_type="user_engagement_role",
        action="role_granted",
        entity_id=str(uuid5(
            NAMESPACE_URL,
            f"role/{body.client_id}/{body.engagement_id}/{user_id}/{audit_role}"
        )),
        actor=user.name,
        data=data,
    )

    try:
        require_system(user, ROLE_GRANT)
    except ApiError as exc:
        if db.get(Client, body.client_id) is None:
            reject_unrecorded(exc, action=audit["action"], entity_type=audit["entity_type"])
        reject_with_audit(db, exc, **audit)

    if role not in ENGAGEMENT_ROLES:
        reject_with_audit(db, ApiError("invalid_role"), **audit)

    if db.get(Engagement, (body.client_id, body.engagement_id)) is None:
        raise ApiError("not_found")

    # Same lock order as account status updates. Do not race grant against deactivation.
    account = db.get(UserAccount, user_id, with_for_update=True)
    credential = db.get(UserCredential, user_id, with_for_update=True)
    if account is None or not account.is_active or account.deleted_at is not None:
        reject_with_audit(db, ApiError("forbidden"), **audit)
    if credential is not None and (
        not credential.is_active or active_lock_until(credential.locked_until) is not None
    ):
        reject_with_audit(db, ApiError("forbidden"), **audit)

    if user_id == user.name:
        reject_with_audit(db, ApiError("forbidden"), **audit)

    grant = UserEngagementRole(
        user_id=user_id,
        client_id=body.client_id,
        engagement_id=body.engagement_id,
        role=role,
        granted_by=user.name,
    )
    db.add(grant)
    try:
        db.flush()
    except IntegrityError as exc:
        api_exc = ApiError("role_already_granted")
        api_exc.__cause__ = exc
        reject_with_audit(db, api_exc, **audit)

    correlation_id = _record_role_change(db, grant, user.name, "role_granted")
    grant_id = grant.id
    notify_active_admins(
        db,
        notification_type="role_granted",
        title="Đã cấp vai trò",
        message=f"Đã cấp vai trò {role} cho tài khoản {user_id}.",
    )
    db.commit()
    _log_role_change(grant_id, "role_granted", correlation_id)
    response.headers["X-Correlation-ID"] = correlation_id
    db.refresh(grant)
    return _grant_out(grant)


@router.patch("/admin/engagement-roles/{grant_id}", response_model=GrantOut, tags=["admin"])
def update_role(grant_id: int, body: GrantUpdate, response: Response,
                db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        require_system(user, ROLE_GRANT)
    except ApiError as exc:
        target = db.get(UserEngagementRole, grant_id)
        if target is None:
            reject_unrecorded(exc, action="role_updated", entity_type="user_engagement_role")
        reject_with_audit(
            db, exc, client_id=target.client_id, entity_type="user_engagement_role",
            entity_id=str(target.id), action="role_updated", actor=user.name,
            data=_role_change_data(target.user_id, target.engagement_id, target.role),
        )

    target = db.get(UserEngagementRole, grant_id)
    if target is None or target.revoked_at is not None:
        raise ApiError("not_found")
    # Keep account/credential lock order consistent with role creation and account status changes.
    account = db.get(UserAccount, target.user_id, with_for_update=True)
    credential = db.get(UserCredential, target.user_id, with_for_update=True)
    grant = db.get(UserEngagementRole, grant_id, with_for_update=True, populate_existing=True)
    if grant is None or grant.revoked_at is not None:
        raise ApiError("not_found")
    if account is None or not account.is_active or account.deleted_at is not None or (
        credential is not None and (not credential.is_active or active_lock_until(credential.locked_until) is not None)
    ):
        reject_with_audit(
            db, ApiError("forbidden"), client_id=grant.client_id, entity_type="user_engagement_role",
            entity_id=str(grant.id), action="role_updated", actor=user.name,
            data=_role_change_data(grant.user_id, grant.engagement_id, grant.role),
        )
    if grant.user_id == user.name:
        reject_with_audit(
            db, ApiError("forbidden"), client_id=grant.client_id, entity_type="user_engagement_role",
            entity_id=str(grant.id), action="role_updated", actor=user.name,
            data=_role_change_data(grant.user_id, grant.engagement_id, grant.role),
        )
    if body.role not in ENGAGEMENT_ROLES:
        reject_with_audit(
            db, ApiError("invalid_role"), client_id=grant.client_id, entity_type="user_engagement_role",
            entity_id=str(grant.id), action="role_updated", actor=user.name,
            data=_role_change_data(grant.user_id, grant.engagement_id, grant.role),
        )
    if grant.role == body.role:
        return _grant_out(grant)

    previous_role = grant.role
    grant.role = body.role
    correlation_id = add_audit(
        db,
        client_id=grant.client_id,
        entity_type="user_engagement_role",
        entity_id=str(grant.id),
        action="role_updated",
        actor=user.name,
        data={
            "user_id": grant.user_id,
            "engagement_id": grant.engagement_id,
            "previous_role": previous_role,
            "role": grant.role,
            "active": True,
        },
    )
    notify_active_admins(
        db,
        notification_type="role_updated",
        title="Đã cập nhật vai trò",
        message=f"Đã đổi vai trò của tài khoản {grant.user_id} thành {grant.role}.",
    )
    db.commit()
    _log_role_change(grant.id, "role_updated", correlation_id)
    response.headers["X-Correlation-ID"] = correlation_id
    db.refresh(grant)
    return _grant_out(grant)


@router.delete("/admin/engagement-roles/{grant_id}", status_code=204, tags=["admin"])
def revoke_role(grant_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Thu hồi: ghi `revoked_at`, giữ lại lịch sử cấp quyền."""
    try:
        require_system(user, ROLE_GRANT)
    except ApiError as exc:
        target = db.get(UserEngagementRole, grant_id)
        if target is None:
            reject_unrecorded(exc, action="role_revoked", entity_type="user_engagement_role")
        reject_with_audit(db, exc, client_id=target.client_id, entity_type="user_engagement_role",
                          entity_id=str(target.id), action="role_revoked", actor=user.name,
                          data=_role_change_data(target.user_id, target.engagement_id, target.role))
    grant = db.get(UserEngagementRole, grant_id, with_for_update=True)
    if grant is None or grant.revoked_at is not None:
        raise ApiError("not_found")
    grant.revoked_at = datetime.now(timezone.utc)
    correlation_id = _record_role_change(db, grant, user.name, "role_revoked")
    notify_active_admins(
        db,
        notification_type="role_revoked",
        title="Đã thu hồi vai trò",
        message=f"Đã thu hồi vai trò {grant.role} của tài khoản {grant.user_id}.",
    )
    db.commit()
    _log_role_change(grant_id, "role_revoked", correlation_id)
    return Response(status_code=204, headers={"X-Correlation-ID": correlation_id})
