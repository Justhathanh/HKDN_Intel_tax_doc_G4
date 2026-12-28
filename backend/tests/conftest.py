import hashlib
import os
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", f"sqlite:///{_tmp}/test.db")
os.environ["ORIGINALS_DIR"] = f"{_tmp}/originals"
# Khóa ký token chỉ dùng trong test (không phải bí mật thật).
os.environ["AUTH_JWT_SECRET"] = "test-only-signing-key-not-a-secret-0001"
os.environ.pop("AUTH_JWKS_URL", None)
os.environ.pop("AUTH_DEV_LOGIN", None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.auth import issue_dev_token  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    Batch, Client, Engagement, UserAccount, UserEngagementRole,
    UserSystemRole,
)

LEGACY_ADMIN_PREFIX = "legacy-admin:"


def _ensure_account(db, user_id: str, business_role: str | None) -> None:
    account = db.get(UserAccount, user_id)
    if account is None:
        db.add(UserAccount(
            user_id=user_id,
            display_name=user_id,
            business_role=business_role,
            is_active=True,
        ))
    elif account.business_role != business_role:
        raise AssertionError(
            f"Principal {user_id!r} ?? c? business_role={account.business_role!r}, "
            f"kh?ng th? d?ng role {business_role!r} trong c?ng test."
        )


def _ensure_system_admin(db, user_id: str) -> None:
    _ensure_account(db, user_id, None)
    if db.scalar(select(UserSystemRole.id).where(
        UserSystemRole.user_id == user_id,
        UserSystemRole.revoked_at.is_(None),
    )) is None:
        db.add(UserSystemRole(
            user_id=user_id,
            role="administrator",
            granted_by="test-setup",
        ))


def _ensure_manager(db, user_id: str, client_id: str, engagement_id: str) -> None:
    _ensure_account(db, user_id, "engagement_manager")
    if db.get(Engagement, (client_id, engagement_id)) is None:
        db.add(Engagement(client_id=client_id, code=engagement_id))
        db.flush()

    exists = db.scalar(select(UserEngagementRole.id).where(
        UserEngagementRole.user_id == user_id,
        UserEngagementRole.client_id == client_id,
        UserEngagementRole.engagement_id == engagement_id,
        UserEngagementRole.role == "engagement_manager",
        UserEngagementRole.revoked_at.is_(None),
    ))
    if exists is None:
        db.add(UserEngagementRole(
            user_id=user_id,
            client_id=client_id,
            engagement_id=engagement_id,
            role="engagement_manager",
            granted_by="test-setup",
        ))


class LegacyHeaderClient(TestClient):
    """Cho các test viết trước G4T-94 (dùng header X-User / X-Client-Ids) chạy trên xác thực thật.

    CHỈ dùng trong test. Header cũ được đổi thành:
    - token Bearer ký thật cho đúng user;
    - role engagement_manager trong mọi engagement của các khách hàng ghi ở X-Client-Ids (tương đương quyền
      "toàn quyền trên khách hàng" mà các test cũ giả định);
    - tạo khách hàng / pháp nhân đi qua một principal administrator riêng, vì chỉ administrator được làm việc đó.
    Kiểm tra phân quyền thật theo role nằm ở tests/test_tenant_isolation.py và tests/test_role_permissions.py,
    các test đó gửi token thật, không qua lớp chuyển đổi này.
    """

    def request(self, method, url, *args, headers=None, **kwargs):
        headers = dict(headers or {})
        user = headers.pop("X-User", None)
        business_role = headers.pop("X-Business-Role", "requester")
        # Legacy test fixtures historically used labels such as KH-1 as tax IDs.
        # Keep those test-only principals compatible with strict production validation.
        body = kwargs.get("json")
        if user and method.upper() == "POST" and str(url).split("?")[0] == "/clients" and isinstance(body, dict):
            tax_id = body.get("tax_id")
            import re
            if isinstance(tax_id, str) and tax_id.strip() and not re.fullmatch(r"\d{10}(?:-\d{3})?", tax_id.strip()):
                numeric = int(hashlib.sha256(tax_id.strip().encode("utf-8")).hexdigest()[:16], 16) % 10_000_000_000
                kwargs["json"] = {**body, "tax_id": f"{numeric:010d}"}
        client_ids = {c.strip() for c in headers.pop("X-Client-Ids", "").split(",") if c.strip()}
        if user and "Authorization" not in headers:
            principal = self._prepare(
                user, client_ids, method.upper(), str(url), kwargs.get("json"), business_role
            )
            headers["Authorization"] = f"Bearer {issue_dev_token(principal)}"
        return super().request(method, url, *args, headers=headers, **kwargs)

    @staticmethod
    def _prepare(
        user: str, client_ids: set[str], method: str, url: str, body,
        business_role: str,
    ) -> str:
        path = url.split("?")[0]
        with SessionLocal() as db:
            existing = set(db.scalars(select(Client.id).where(Client.id.in_(client_ids)))) if client_ids else set()
            admin_route = method == "POST" and (
                path == "/clients"
                or (path.startswith("/clients/") and path.endswith("/entities") and path.split("/")[2] in existing))
            if admin_route:
                principal = LEGACY_ADMIN_PREFIX + user
                _ensure_system_admin(db, principal)
                db.commit()
                return principal
            _ensure_account(db, user, business_role)
            pairs = set(db.execute(select(Batch.client_id, Batch.engagement_id)
                                   .where(Batch.client_id.in_(existing))).all()) if existing else set()
            pairs |= set(db.execute(select(Engagement.client_id, Engagement.code)
                                    .where(Engagement.client_id.in_(existing))).all()) if existing else set()
            if method == "POST" and path == "/batches" and isinstance(body, dict) \
                    and body.get("client_id") in existing and body.get("engagement_id"):
                requested_pair = (body["client_id"], body["engagement_id"])
                pairs.add(requested_pair)
                # Older tests create batches against an engagement code without
                # explicitly creating the Engagement row first. Keep that legacy
                # setup inside this test-only adapter so production RBAC stays strict.
                if db.get(Engagement, requested_pair) is None:
                    db.add(Engagement(client_id=requested_pair[0], code=requested_pair[1]))
                    db.flush()
            # Quyền khớp đúng X-Client-Ids của request này (cùng user có thể gửi bộ khách hàng khác nhau)
            for grant in db.scalars(select(UserEngagementRole).where(
                    UserEngagementRole.user_id == user,
                    UserEngagementRole.granted_by.in_({"test-setup", "test-legacy-adapter"}),
                    UserEngagementRole.revoked_at.is_(None))):
                if (grant.client_id, grant.engagement_id) not in pairs:
                    db.delete(grant)
            db.flush()
            for client_id, engagement_id in pairs:
                exists = db.scalar(select(UserEngagementRole.id).where(
                    UserEngagementRole.user_id == user,
                    UserEngagementRole.client_id == client_id,
                    UserEngagementRole.engagement_id == engagement_id,
                    UserEngagementRole.role == business_role,
                    UserEngagementRole.revoked_at.is_(None),
                ))
                if exists is None:
                    db.add(UserEngagementRole(
                        user_id=user,
                        client_id=client_id,
                        engagement_id=engagement_id,
                        role=business_role,
                        granted_by="test-legacy-adapter",
                    ))
            db.commit()
        return user


@pytest.fixture()
def api():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return LegacyHeaderClient(app)
