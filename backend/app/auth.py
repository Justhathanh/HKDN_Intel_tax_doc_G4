"""Xác thực tạm cho môi trường phát triển.

KHÔNG dùng với dữ liệu thật: Sprint 1 thay bằng Keycloak, MFA và phân quyền 4 vai trò (SEC 01).
"""
from dataclasses import dataclass

from fastapi import Header
from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import ApiError
from .models import UserEngagementRole


@dataclass
class User:
    name: str
    client_ids: set[str]


def current_user(x_user: str | None = Header(None), x_client_ids: str = Header("")) -> User:
    if not x_user:
        raise ApiError("unauthenticated")
    return User(x_user, {c.strip() for c in x_client_ids.split(",") if c.strip()})


def require_scope(user: User, client_id: str) -> None:
    if client_id not in user.client_ids:
        # 404 để không tiết lộ sự tồn tại của dữ liệu khách hàng khác
        raise ApiError("not_found")


def require_engagement_assignment(
    db: Session, authenticated_user_id: str, client_id: str, engagement_id: str,
) -> None:
    """Require an active database grant for an already authenticated principal.

    Draft: callers must supply a trusted identity from the authentication layer.
    Header values must never establish grants.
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
