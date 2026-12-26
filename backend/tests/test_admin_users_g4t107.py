"""G4T-107: real API, no fake role switching, isolated test DB."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.domain_models import AuditLog, SystemAuditLog
from app.models import Client, Engagement, UserAccount, UserCredential, UserEngagementRole, UserSystemRole
from app.passwords import verify_password
from tests.authz_world import bearer, build_world, ADMIN
from tests.test_auth_oidc import oidc  # noqa: F401 - local test JWKS server

PASSWORD = "G4T107-test-password-only!"


@pytest.fixture
def admin_world(api):
    with SessionLocal() as db:
        db.add_all([Client(id="a", name="A", tax_id="100"), Client(id="b", name="B", tax_id="200")])
        db.flush()
        db.add_all([Engagement(client_id="a", code="A1"), Engagement(client_id="b", code="B1"),
                    UserSystemRole(user_id="admin", role="administrator", granted_by="test"),
                    UserEngagementRole(user_id="requester", client_id="a", engagement_id="A1",
                                       role="requester", granted_by="admin")])
        db.commit()
    return bearer("admin")


def create(api, headers, uid="new-a", role="requester", **overrides):
    body = {"user_id": uid, "display_name": "Test name", "password": PASSWORD, "role": role}
    if role in ("requester", "reviewer", "engagement_manager"):
        body.update(client_id="a", engagement_id="A1")
    body.update(overrides)
    return api.post("/admin/users", json=body, headers=headers)


def login(api, uid):
    return api.post("/auth/login", json={"username": uid, "password": PASSWORD})


def token(r):
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.mark.parametrize("role", ["requester", "reviewer", "engagement_manager"])
def test_create_scoped_users_and_login(api, admin_world, role):
    r = create(api, admin_world, role=role)
    assert r.status_code == 201, r.text
    assert r.json()["engagement_roles"][0]["role"] == role
    assert r.json()["engagement_roles"][0]["client_id"] == "a"
    assert PASSWORD not in r.text and "password_hash" not in r.text
    h = token(login(api, "new-a"))
    me = api.get("/me", headers=h).json()
    assert me["system_roles"] == []
    assert [(e["client_id"], e["engagement_id"], e["roles"]) for e in me["engagements"]] == [("a", "A1", [role])]
    with SessionLocal() as db:
        assert verify_password(PASSWORD, db.get(UserCredential, "new-a").password_hash)
        audit = db.scalar(select(SystemAuditLog).where(SystemAuditLog.action == "user_created"))
        assert audit.correlation_id == r.headers["X-Correlation-ID"]
        assert PASSWORD not in json.dumps(audit.details)
        assert db.scalar(select(AuditLog).where(AuditLog.correlation_id == audit.correlation_id)).action == "role_granted"


def test_update_lock_unlock_invalidates_old_token(api, admin_world):
    assert create(api, admin_world).status_code == 201
    old = token(login(api, "new-a"))
    edited = api.patch("/admin/users/new-a", json={"display_name": "Updated"}, headers=admin_world)
    assert edited.status_code == 200 and edited.json()["display_name"] == "Updated"
    locked = api.patch("/admin/users/new-a/status", json={"is_active": False}, headers=admin_world)
    assert locked.status_code == 200 and locked.json()["is_active"] is False
    assert login(api, "new-a").status_code == 401
    assert api.get("/me", headers=old).status_code == 401
    assert api.get("/clients", headers=old).status_code == 401
    unlocked = api.patch("/admin/users/new-a/status", json={"is_active": True}, headers=admin_world)
    assert unlocked.status_code == 200 and unlocked.json()["is_active"] is True
    assert api.get("/me", headers=old).status_code == 401
    assert api.get("/me", headers=token(login(api, "new-a"))).status_code == 200
    logs = api.get("/admin/system-audit", headers=admin_world).json()
    assert {i["action"] for i in logs} >= {"user_created", "user_updated", "user_locked", "user_unlocked"}
    assert "Updated" not in json.dumps(logs) and PASSWORD not in json.dumps(logs)


def test_role_only_legacy_identity_can_be_managed_without_password(api, admin_world):
    h = bearer("requester")
    assert api.get("/me", headers=h).status_code == 200
    assert api.patch("/admin/users/requester/status", json={"is_active": False}, headers=admin_world).status_code == 200
    assert api.get("/me", headers=h).status_code == 401
    assert api.patch("/admin/users/requester/status", json={"is_active": True}, headers=admin_world).status_code == 200
    assert api.get("/me", headers=h).status_code == 401
    with SessionLocal() as db:
        assert db.get(UserCredential, "requester") is None


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/admin/users", None), ("GET", "/admin/system-audit", None),
    ("POST", "/admin/users", {"user_id":"eve","role":"administrator"}),
    ("PATCH", "/admin/users/admin", {"display_name":"evil"}),
    ("PATCH", "/admin/users/admin/status", {"is_active":False}),
])
def test_non_admin_cannot_manage_users(api, admin_world, method, path, body):
    kwargs = {"json": body} if body is not None else {}
    assert api.request(method, path, headers=bearer("requester"), **kwargs).status_code == 403
    assert api.request(method, path, **kwargs).status_code == 401


def test_self_escalation_admin_and_password_takeover_denied(api, admin_world):
    assert create(api, admin_world, role="administrator").status_code == 403
    assert create(api, admin_world, uid="requester").status_code == 409
    assert api.post("/admin/engagement-roles", headers=admin_world, json={
        "user_id":"admin","client_id":"a","engagement_id":"A1","role":"reviewer"}).status_code == 403
    assert api.patch("/admin/users/admin/status", headers=admin_world, json={"is_active":False}).status_code == 403
    assert api.get("/me", headers=admin_world).json()["engagements"] == []
    with SessionLocal() as db:
        assert db.get(UserCredential, "requester") is None
        assert db.get(UserAccount, "new-a") is None
        assert db.scalar(select(UserEngagementRole.id).where(UserEngagementRole.user_id == "admin")) is None


def test_scope_validation_and_revoke(api, admin_world):
    assert create(api, admin_world, engagement_id="B1").status_code == 404
    assert create(api, admin_world, role="made_up").status_code == 400
    assert create(api, admin_world).status_code == 201
    h = token(login(api, "new-a"))
    gid = api.get("/admin/users", headers=admin_world).json()["items"]
    grant = next(i for i in gid if i["user_id"] == "new-a")["engagement_roles"][0]["id"]
    assert api.delete(f"/admin/engagement-roles/{grant}", headers=admin_world).status_code == 204
    assert api.get("/me", headers=h).json()["engagements"] == []
    assert api.get("/clients", headers=h).json() == []
    assert api.post("/admin/engagement-roles", headers=admin_world, json={
        "user_id":"new-a","client_id":"b","engagement_id":"B1","role":"reviewer"}).status_code == 201
    assert api.get("/me", headers=h).json()["engagements"][0]["client_id"] == "b"


def test_validation_never_echoes_credentials(api, admin_world):
    r = api.post("/admin/users", headers=admin_world,
        json={"user_id":"x","password":{"secret":PASSWORD},"unexpected":PASSWORD})
    assert r.status_code == 422 and PASSWORD not in r.text
    assert create(api, admin_world, password="short").status_code == 400
    assert create(api, admin_world, permissions=["document.read"]).status_code == 422


def test_admin_without_business_scope_cannot_read_documents(api):
    w = build_world(api)
    h = bearer(ADMIN)
    for suffix in ("", "/original", "/extraction", "/integrity"):
        assert api.get(f"/documents/{w['doc_b']}{suffix}", headers=h).status_code == 404
    assert api.get("/submissions", headers=h).json()["total"] == 0


def test_oidc_lock_and_fresh_token(api, admin_world, oidc):
    admin = oidc(preferred_username="admin")
    r = api.post("/admin/users", headers=admin, json={
        "user_id":"oidc-user", "role":"reviewer","client_id":"a","engagement_id":"A1"})
    assert r.status_code == 201, r.text
    old = oidc(preferred_username="oidc-user", iat=datetime.now(timezone.utc)-timedelta(seconds=10))
    assert api.get("/me", headers=old).status_code == 200
    assert api.patch("/admin/users/oidc-user/status", json={"is_active":False},headers=admin).status_code == 200
    assert api.get("/me", headers=old).status_code == 401
    assert api.patch("/admin/users/oidc-user/status", json={"is_active":True},headers=admin).status_code == 200
    assert api.get("/me", headers=old).status_code == 401
    # A genuinely new IdP token must be minted after the cutoff; avoid sleep by testing
    # a verified token after the next clock tick.
    import time
    time.sleep(1.1)
    fresh = oidc(preferred_username="oidc-user")
    assert api.get("/me", headers=fresh).status_code == 200
    with SessionLocal() as db:
        assert db.get(UserCredential,"oidc-user") is None


def test_create_admin_account_then_operator_grant_and_revoke(api, admin_world, monkeypatch):
    from scripts.grant_system_admin import main
    import sys
    r = create(api, admin_world, uid="new-admin", role=None)
    assert r.status_code == 201 and r.json()["system_roles"] == []
    assert login(api, "new-admin").status_code == 401
    monkeypatch.setattr(sys, "argv", ["grant_system_admin", "new-admin", "--granted-by", "test-operator"])
    main()
    h = token(login(api, "new-admin"))
    me = api.get("/me", headers=h).json()
    assert me["system_roles"] == ["administrator"] and me["engagements"] == []
    assert api.get("/admin/users", headers=h).status_code == 200
    assert api.patch("/admin/users/new-admin/status", json={"is_active":False}, headers=admin_world).status_code == 403
    monkeypatch.setattr(sys, "argv", ["grant_system_admin", "new-admin", "--revoke", "--granted-by", "test-operator"])
    main()
    assert api.get("/admin/users", headers=h).status_code == 403
    assert api.patch("/admin/users/new-admin/status", json={"is_active":False}, headers=admin_world).status_code == 200
    audit = api.get("/admin/system-audit", headers=admin_world).json()
    assert {a["action"] for a in audit if a["target_user_id"] == "new-admin"} >= {
        "user_created", "system_role_granted", "system_role_revoked", "user_locked"}


def test_system_audit_migration_is_append_only(api):
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import DBAPIError

    from app.db import engine

    previous = import_module("migrations.versions.0010_audit_append_only")
    migration = import_module("migrations.versions.0016_admin_accounts")
    # The test fixture provisions the current schema via create_all, not Alembic.
    # Recreate only the two new tables via the actual migration on the test DB.
    with engine.begin() as conn:
        SystemAuditLog.__table__.drop(conn)
        UserAccount.__table__.drop(conn)
        with Operations.context(MigrationContext.configure(conn)):
            previous.upgrade()
            migration.upgrade()
    try:
        with engine.begin() as conn:
            conn.execute(text("""INSERT INTO system_audit_logs
                (id, actor, target_user_id, action, outcome, correlation_id, details, created_at)
                VALUES ('event-1','operator','account','user_created','success','cid','{}',CURRENT_TIMESTAMP)"""))
        commands = ["UPDATE system_audit_logs SET actor='changed'", "DELETE FROM system_audit_logs"]
        if engine.dialect.name == "postgresql":
            commands.append("TRUNCATE system_audit_logs")
        for sql in commands:
            with pytest.raises(DBAPIError):
                with engine.begin() as conn:
                    conn.execute(text(sql))
        with engine.begin() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM system_audit_logs")).scalar() == 1
    finally:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                migration.downgrade()
                previous.downgrade()
            assert not inspect(conn).has_table("system_audit_logs")
            assert not inspect(conn).has_table("user_accounts")
