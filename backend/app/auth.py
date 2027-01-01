"""Xác thực người dùng bằng Bearer token theo chuẩn OIDC (G4T-94, RFP SEC 01).

- Mọi API (trừ /health) đòi header `Authorization: Bearer <token>`. Backend kiểm chữ ký, `iss`, `aud`, `exp`;
  danh tính là claim `AUTH_USER_CLAIM` (mặc định `sub`; với Keycloak dùng `preferred_username` để mã người dùng
  trong bảng phân quyền là tên đăng nhập). Không còn tin header `X-User` / `X-Client-Ids` do người gọi tự gửi.
- Quyền KHÔNG nằm trong token: mỗi request đọc lại bảng `user_system_roles` và `user_engagement_roles`, nên
  thu hồi quyền có hiệu lực ngay, không phải chờ token hết hạn.
- Khóa ký:
  * `AUTH_JWKS_URL` (RS256, ví dụ JWKS của Keycloak) khi có máy chủ xác thực thật;
  * không có thì dùng `AUTH_JWT_SECRET` (HS256), chỉ cho môi trường phát triển và test.
  Không cấu hình gì thì mọi request bị từ chối 401 (không có chế độ "mở" mặc định).
- `issue_dev_token` + API `POST /auth/dev-token` chỉ dùng khi `AUTH_DEV_LOGIN=1` VÀ chưa cấu hình `AUTH_JWKS_URL`.
  Khi đã dùng Keycloak (đăng nhập bằng tên đăng nhập + mật khẩu + MFA), API dev tự tắt.
"""
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from .db import get_db
from .errors import ApiError
from .models import UserAccount, UserCredential, UserEngagementRole, UserSystemRole

DEV_SECRET_MIN_LENGTH = 32


def _issuer() -> str:
    return os.getenv("AUTH_ISSUER", "thtax-dev")


def _audience() -> str:
    return os.getenv("AUTH_AUDIENCE", "thtax-api")


def _user_claim() -> str:
    return os.getenv("AUTH_USER_CLAIM", "sub").strip() or "sub"


def dev_login_enabled() -> bool:
    if os.getenv("AUTH_JWKS_URL"):
        return False
    return os.getenv("AUTH_DEV_LOGIN", "").strip().lower() in {"1", "true", "yes", "on"}


# Các giá trị mẫu đã từng nằm công khai trong repo: coi như chưa cấu hình khóa.
PUBLIC_EXAMPLE_SECRETS = frozenset({
    "dev_only_change_me_signing_key_0001",
    "change_this_to_a_random_secret_at_least_32_chars",
})


def _dev_secret() -> str | None:
    secret = os.getenv("AUTH_JWT_SECRET", "")
    if len(secret) < DEV_SECRET_MIN_LENGTH or secret in PUBLIC_EXAMPLE_SECRETS:
        return None
    return secret


def local_signing_configured() -> bool:
    """Có khóa HS256 hợp lệ để ký token đăng nhập bằng mật khẩu / token dev."""
    return _dev_secret() is not None


_jwks_client: jwt.PyJWKClient | None = None


def _signing_key(token: str):
    global _jwks_client
    jwks_url = os.getenv("AUTH_JWKS_URL")
    if jwks_url:
        if _jwks_client is None or _jwks_client.uri != jwks_url:
            _jwks_client = jwt.PyJWKClient(jwks_url)
        return _jwks_client.get_signing_key_from_jwt(token).key, ["RS256"]
    secret = _dev_secret()
    if secret is None:
        raise ApiError("unauthenticated")
    return secret, ["HS256"]


def _verify_token_claims(token: str) -> tuple[str, dict]:
    """Trả mã người dùng (claim `AUTH_USER_CLAIM`) của token hợp lệ.

    Mọi lỗi (chữ ký, hết hạn, sai iss/aud, thiếu claim) đều là 401.
    """
    try:
        key, algorithms = _signing_key(token)
        claims = jwt.decode(token, key, algorithms=algorithms, audience=_audience(), issuer=_issuer(),
                            options={"require": ["exp", "sub", "iss", "aud"]})
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - không lộ lý do cụ thể cho người gọi
        raise ApiError("unauthenticated") from exc
    user_id = claims.get(_user_claim())
    if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 128:
        raise ApiError("unauthenticated")
    return user_id.strip(), claims


def verify_token(token: str) -> str:
    return _verify_token_claims(token)[0]


def issue_dev_token(
    user_id: str,
    ttl_minutes: int = 60,
    *,
    token_version: int = 0,
    password_change_required: bool = False,
) -> str:
    """Ký token HS256 cho môi trường phát triển/test. Không dùng khi đã cấu hình AUTH_JWKS_URL."""
    secret = _dev_secret()
    if secret is None or os.getenv("AUTH_JWKS_URL"):
        raise RuntimeError("Chưa cấu hình AUTH_JWT_SECRET (>= 32 ký tự) cho môi trường phát triển")
    now = datetime.now(timezone.utc)
    claims = {"sub": user_id, "iss": _issuer(), "aud": _audience(), "iat": now,
              "account_version": token_version, "exp": now + timedelta(minutes=ttl_minutes)}
    if password_change_required:
        claims["password_change_required"] = True
    user_claim = _user_claim()
    if user_claim != "sub":
        claims[user_claim] = user_id
    return jwt.encode(claims, secret, algorithm="HS256")


@dataclass
class User:
    """Người dùng đã xác thực, kèm quyền đang hiệu lực đọc từ database ở request này."""

    name: str  # user_id (claim `sub`); giữ tên `name` vì đã dùng làm `actor` trong lịch sử tài liệu
    system_roles: set[str] = field(default_factory=set)
    # (client_id, engagement_id) -> các role đang hiệu lực
    engagement_roles: dict[tuple[str, str], set[str]] = field(default_factory=dict)

    @property
    def is_admin(self) -> bool:
        return "administrator" in self.system_roles


def load_user(db: Session, user_id: str) -> User:
    user = User(user_id)
    user.system_roles = set(db.scalars(
        select(UserSystemRole.role).where(
            UserSystemRole.user_id == user_id,
            UserSystemRole.revoked_at.is_(None),
        )
    ))

    account = db.get(UserAccount, user_id)
    if account is None or not account.is_active:
        return user

    assignments = db.execute(
        select(
            UserEngagementRole.client_id,
            UserEngagementRole.engagement_id,
            UserEngagementRole.role,
        ).where(
            UserEngagementRole.user_id == user_id,
            UserEngagementRole.revoked_at.is_(None),
        )
    )
    for client_id, engagement_id, role in assignments:
        user.engagement_roles.setdefault(
            (client_id, engagement_id), set()
        ).add(role)

    return user


_bearer = HTTPBearer(auto_error=False, description="Access token (JWT). Môi trường dev lấy ở POST /auth/dev-token.")


def current_user(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
                 db: Session = Depends(get_db)) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials.strip():
        raise ApiError("unauthenticated")
    user_id, claims = _verify_token_claims(credentials.credentials.strip())
    account = db.get(UserAccount, user_id)
    credential = db.get(UserCredential, user_id, options=[load_only(
        UserCredential.user_id, UserCredential.is_active
    )])
    if (account and not account.is_active) or (credential and not credential.is_active):
        raise ApiError("unauthenticated")
    if account:
        if os.getenv("AUTH_JWKS_URL"):
            # A token minted before account lock/unlock must not become valid again.
            if account.oidc_invalid_before and (
                type(claims.get("iat")) is not int or claims["iat"] <= account.oidc_invalid_before
            ):
                raise ApiError("unauthenticated")
        elif claims.get("account_version", 0) != account.token_version:
            raise ApiError("unauthenticated")
    if claims.get("password_change_required") is True and request.url.path != "/auth/password/change":
        raise ApiError("password_change_required")
    return load_user(db, user_id)


def require_engagement_assignment(
    db: Session, authenticated_user_id: str, client_id: str, engagement_id: str,
) -> None:
    """Có ít nhất một phân công còn hiệu lực đúng cặp client + engagement (G4T-65), không thì 404.

    Kiểm tra theo quyền cụ thể của từng thao tác nằm ở `authz.py`.
    """
    grant = db.scalar(
        select(UserEngagementRole.user_id).where(
            UserEngagementRole.user_id == authenticated_user_id,
            UserEngagementRole.client_id == client_id,
            UserEngagementRole.engagement_id == engagement_id,
            UserEngagementRole.revoked_at.is_(None),
        ).limit(1)
    )
    if grant is None:
        raise ApiError("not_found")

