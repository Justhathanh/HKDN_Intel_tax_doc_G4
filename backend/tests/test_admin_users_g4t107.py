"""G4T-107: account lifecycle and per-engagement business role assignment."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select

from app.db import SessionLocal, engine
from app.domain_models import AuditLog, SystemAuditLog
from app.passwords import hash_password
from app.models import UserAccount, UserCredential, UserEngagementRole
from tests.authz_world import ADMIN, bearer, build_world
from tests.test_auth_oidc import oidc  # noqa: F401

PASSWORD = "G4T107-test-password-only!"


def test_one_account_can_have_different_roles_per_engagement(api, monkeypatch):
    world = build_world(api)
    admin = bearer(ADMIN)

    created = api.post("/admin/users", headers=admin, json={
        "user_id": "multi-role-user",
        "display_name": "Multi Role User",
    })
    assert created.status_code == 201, created.text
    assert created.json()["engagement_roles"] == []
    assert "business_role" not in created.json()

    grants = [
        ("A", "E1", "requester"),
        ("A", "E2", "reviewer"),
        ("B", "E1", "engagement_manager"),
    ]
    for client_key, engagement_id, role in grants:
        response = api.post("/admin/engagement-roles", headers=admin, json={
            "user_id": "multi-role-user",
            "client_id": world["client"][client_key],
            "engagement_id": engagement_id,
            "role": role,
        })
        assert response.status_code == 201, response.text
        assert response.json()["role"] == role

    same_scope_second_role = api.post("/admin/engagement-roles", headers=admin, json={
        "user_id": "multi-role-user",
        "client_id": world["client"]["A"],
        "engagement_id": "E1",
        "role": "reviewer",
    })
    assert same_scope_second_role.status_code == 409, same_scope_second_role.text

    # Account + roles alone must not enable password login.
    assert api.post("/auth/login", json={
        "username": "multi-role-user", "password": PASSWORD,
    }).status_code == 401
    # Only the independent server operator provisions the actual credential.
    from scripts.set_user_password import main as provision
    monkeypatch.setattr("sys.argv", ["set_user_password", "multi-role-user"])
    monkeypatch.setattr("getpass.getpass", lambda prompt: PASSWORD)
    provision()
    login = api.post("/auth/login", json={
        "username": "multi-role-user", "password": PASSWORD,
    })
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = api.get("/me", headers=headers)
    assert me.status_code == 200, me.text

    actual = {
        (item["client_id"], item["engagement_id"]): item["roles"]
        for item in me.json()["engagements"]
    }
    assert actual == {
        (world["client"]["A"], "E1"): ["requester"],
        (world["client"]["A"], "E2"): ["reviewer"],
        (world["client"]["B"], "E1"): ["engagement_manager"],
    }

    with SessionLocal() as db:
        account = db.get(UserAccount, "multi-role-user")
        assert account is not None
        assert not hasattr(account, "business_role")
        rows = db.query(UserEngagementRole).filter_by(
            user_id="multi-role-user", revoked_at=None
        ).all()
        assert {(row.client_id, row.engagement_id, row.role) for row in rows} == {
            (world["client"]["A"], "E1", "requester"),
            (world["client"]["A"], "E2", "reviewer"),
            (world["client"]["B"], "E1", "engagement_manager"),
        }


def test_user_creation_does_not_assign_business_role(api):
    world = build_world(api)
    response = api.post("/admin/users", headers=bearer(ADMIN), json={
        "user_id": "unassigned-user",
        "display_name": "Unassigned",
    })
    assert response.status_code == 201, response.text
    assert response.json()["engagement_roles"] == []
    assert api.get("/admin/users", headers=bearer(ADMIN)).status_code == 200

    duplicate = api.post("/admin/users", headers=bearer(ADMIN), json={
        "user_id": "unassigned-user",
        "display_name": "Duplicate",
    })
    assert duplicate.status_code == 409
    assert duplicate.headers.get("X-Correlation-ID")

    # A role is mandatory on the scoped grant endpoint; it cannot be inferred
    # from an account-global profile field.
    missing_role = api.post("/admin/engagement-roles", headers=bearer(ADMIN), json={
        "user_id": "unassigned-user",
        "client_id": world["client"]["A"],
        "engagement_id": "E1",
    })
    assert missing_role.status_code == 422



def _system_denial(db, r, code):
    assert r.status_code == 403, r.text
    assert r.json()["error_code"] == code
    cid = r.headers["X-Correlation-ID"]
    audit = db.scalar(select(SystemAuditLog).where(SystemAuditLog.correlation_id == cid))
    assert audit is not None
    assert audit.outcome == "denied"
    assert audit.details["error_code"] == code
    assert PASSWORD not in r.text and PASSWORD not in json.dumps(audit.details)
    return audit


def test_admin_cannot_provision_known_password_and_impersonate(api, caplog):
    world = build_world(api)
    admin = bearer(ADMIN)
    with caplog.at_level("INFO"):
        r = api.post("/admin/users", headers=admin, json={
            "user_id": "Admin-Made-Reviewer", "password": PASSWORD,
        })
    with SessionLocal() as db:
        audit = _system_denial(db, r, "credential_operator_only")
        assert audit.action == "user_created"
        assert audit.target_user_id == "admin-made-reviewer"
        assert db.get(UserAccount, "admin-made-reviewer") is None
        assert db.get(UserCredential, "admin-made-reviewer") is None
    lines = [record.getMessage() for record in caplog.records
             if "audit_event action=user_created" in record.getMessage()
             and r.headers["X-Correlation-ID"] in record.getMessage()]
    assert len(lines) == 1
    assert "entity_id=-" in lines[0]
    assert "admin-made-reviewer" not in lines[0].lower()
    assert PASSWORD not in caplog.text
    assert api.post("/admin/users", headers=admin, json={
        "user_id": "admin-made-reviewer",
    }).status_code == 201
    grant = api.post("/admin/engagement-roles", headers=admin, json={
        "user_id": "admin-made-reviewer", "client_id": world["client"]["A"],
        "engagement_id": "E1", "role": "reviewer",
    })
    assert grant.status_code == 201, grant.text
    assert api.post("/auth/login", json={
        "username": "admin-made-reviewer", "password": PASSWORD,
    }).status_code == 401
    assert api.post("/auth/dev-token", json={"user_id": "admin-made-reviewer"}).status_code == 404
    assert api.get(f"/documents/{world['doc_req_a']}", headers=admin).status_code == 404


@pytest.mark.parametrize("kind", ["account", "credential", "temporary"])
def test_role_grant_denied_for_locked_account_audited(api, kind):
    world = build_world(api)
    admin = bearer(ADMIN)
    uid = "locked-user"
    assert api.post("/admin/users", headers=admin, json={"user_id": uid}).status_code == 201
    with SessionLocal() as db:
        if kind == "account":
            db.get(UserAccount, uid).is_active = False
        else:
            db.add(UserCredential(user_id=uid, password_hash=hash_password(PASSWORD),
                is_active=kind != "credential", locked_until=datetime.now(timezone.utc)
                + timedelta(minutes=15) if kind == "temporary" else None))
        db.commit()
    r = api.post("/admin/engagement-roles", headers=admin, json={
        "user_id": uid, "client_id": world["client"]["A"], "engagement_id": "E1", "role": "reviewer",
    })
    assert r.status_code == 403, r.text
    with SessionLocal() as db:
        assert db.scalar(select(UserEngagementRole.id).where(UserEngagementRole.user_id == uid)) is None
        audit = db.scalar(select(AuditLog).where(AuditLog.correlation_id == r.headers["X-Correlation-ID"]))
        assert audit and audit.action == "role_granted"
        assert audit.after_data["outcome"] == "denied"
        assert audit.after_data["error_code"] == "forbidden"


def test_new_username_normalized_and_legacy_case_collision_denied(api):
    world = build_world(api)
    admin = bearer(ADMIN)
    with SessionLocal() as db:
        db.add(UserAccount(user_id="LegacyMixed"))
        db.commit()
    r = api.post("/admin/users", headers=admin, json={"user_id": "NewUser"})
    assert r.status_code == 201 and r.json()["user_id"] == "newuser"
    for alias in ["NEWUSER", "legacymixed", "ADMIN-1"]:
        conflict = api.post("/admin/users", headers=admin, json={"user_id": alias})
        assert conflict.status_code == 409
        with SessionLocal() as db:
            audit = db.scalar(select(SystemAuditLog).where(
                SystemAuditLog.correlation_id == conflict.headers["X-Correlation-ID"]))
            assert audit is not None
            assert audit.action == "user_created"
            assert audit.outcome == "conflict"
            assert audit.details["error_code"] == "user_exists"
            assert audit.target_user_id == alias.lower()
    invalid_uid = "Invalid User"
    invalid = api.post("/admin/users", headers=admin, json={"user_id": invalid_uid})
    assert invalid.status_code == 400
    assert invalid.json()["error_code"] == "invalid_account"
    assert invalid_uid not in invalid.text
    with SessionLocal() as db:
        audit = db.scalar(select(SystemAuditLog).where(
            SystemAuditLog.correlation_id == invalid.headers["X-Correlation-ID"]))
        assert audit is not None
        assert audit.outcome == "denied"
        assert audit.details["error_code"] == "invalid_account"
        assert audit.target_user_id == "-"
        assert db.get(UserAccount, "LegacyMixed") is not None
        assert db.get(UserAccount, "NewUser") is None


def test_temporary_lock_visibility_and_unlock(api):
    world = build_world(api)
    admin = bearer(ADMIN)
    uid = "rev-a"
    with SessionLocal() as db:
        db.add(UserCredential(user_id=uid, password_hash=hash_password(PASSWORD)))
        db.commit()
    for _ in range(5):
        assert api.post("/auth/login", json={"username": uid, "password": "wrong"}).status_code == 401
    result = api.get("/admin/users", headers=admin).json()
    item = next(x for x in result["items"] if x["user_id"] == uid)
    assert item["is_active"] is True and item["locked_until"]
    assert datetime.fromisoformat(item["locked_until"].replace("Z", "+00:00")) > datetime.now(timezone.utc)
    assert api.post("/auth/login", json={"username": uid, "password": PASSWORD}).status_code == 401
    unlocked = api.patch(f"/admin/users/{uid}/status", headers=admin, json={"is_active": True})
    assert unlocked.status_code == 200 and unlocked.json()["locked_until"] is None
    assert api.post("/auth/login", json={"username": uid, "password": PASSWORD}).status_code == 200
    with SessionLocal() as db:
        cred = db.get(UserCredential, uid)
        assert cred.failed_attempts == 0 and cred.locked_until is None
        cred.locked_until = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    data = api.get("/admin/users", headers=admin).json()
    assert next(x for x in data["items"] if x["user_id"] == uid)["locked_until"] is None


def test_admin_users_query_count_is_bounded(api):
    build_world(api)
    admin = bearer(ADMIN)
    with SessionLocal() as db:
        db.add_all([UserAccount(user_id=f"bulk-{i:03d}") for i in range(40)])
        db.commit()
    queries = []
    def record(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)
    event.listen(engine, "before_cursor_execute", record)
    try:
        small = api.get("/admin/users?limit=1", headers=admin)
        count_small = len(queries)
        queries.clear()
        large = api.get("/admin/users?limit=50", headers=admin)
        count_large = len(queries)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert small.status_code == large.status_code == 200
    assert len(large.json()["items"]) > 40
    assert count_large == count_small and count_large <= 12, (count_small, count_large)
    assert "password_hash" not in "\n".join(queries).lower()



def test_oidc_admin_cannot_submit_password(api, oidc):
    from app.models import UserSystemRole
    with SessionLocal() as db:
        db.add(UserAccount(user_id=ADMIN))
        db.add(UserSystemRole(user_id=ADMIN, role="administrator", granted_by="test"))
        db.commit()
    admin = oidc(preferred_username=ADMIN)
    denied = api.post("/admin/users", headers=admin, json={
        "user_id": "oidc-new", "password": PASSWORD,
    })
    with SessionLocal() as db:
        audit = _system_denial(db, denied, "credential_operator_only")
        assert audit.target_user_id == "oidc-new"
    created = api.post("/admin/users", headers=admin, json={"user_id": "OIDC-New"})
    assert created.status_code == 201 and created.json()["user_id"] == "oidc-new"
    assert api.post("/auth/login", json={"username": "oidc-new", "password": PASSWORD}).status_code == 404
    with SessionLocal() as db:
        assert db.get(UserCredential, "oidc-new") is None
