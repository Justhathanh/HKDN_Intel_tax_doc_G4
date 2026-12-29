"""G4T-107: account lifecycle and per-engagement business role assignment."""
from app.db import SessionLocal
from app.models import UserAccount, UserEngagementRole
from tests.authz_world import ADMIN, bearer, build_world

PASSWORD = "G4T107-test-password-only!"


def test_one_account_can_have_different_roles_per_engagement(api):
    world = build_world(api)
    admin = bearer(ADMIN)

    created = api.post("/admin/users", headers=admin, json={
        "user_id": "multi-role-user",
        "display_name": "Multi Role User",
        "password": PASSWORD,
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

    login = api.post("/auth/login", json={
        "username": "multi-role-user",
        "password": PASSWORD,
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
        "password": PASSWORD,
    })
    assert response.status_code == 201, response.text
    assert response.json()["engagement_roles"] == []
    assert api.get("/admin/users", headers=bearer(ADMIN)).status_code == 200

    duplicate = api.post("/admin/users", headers=bearer(ADMIN), json={
        "user_id": "unassigned-user",
        "display_name": "Duplicate",
        "password": PASSWORD,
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


def test_user_creation_can_atomically_assign_scoped_role(api):
    world = build_world(api)
    admin = bearer(ADMIN)
    response = api.post("/admin/users", headers=admin, json={
        "user_id": "initial-role-user",
        "display_name": "Initial Role User",
        "password": PASSWORD,
        "client_id": world["client"]["A"],
        "engagement_id": "E1",
        "role": "reviewer",
    })
    assert response.status_code == 201, response.text
    roles = response.json()["engagement_roles"]
    assert len(roles) == 1
    assert (roles[0]["client_id"], roles[0]["engagement_id"], roles[0]["role"]) == (
        world["client"]["A"], "E1", "reviewer",
    )
    assert roles[0]["permissions"]
    assert response.headers.get("X-Correlation-ID")

    login = api.post("/auth/login", json={"username": "initial-role-user", "password": PASSWORD})
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = api.get("/me", headers=headers)
    assert me.status_code == 200, me.text
    assert [(item["client_id"], item["engagement_id"], item["roles"])
            for item in me.json()["engagements"]] == [
        (world["client"]["A"], "E1", ["reviewer"]),
    ]

    incomplete = api.post("/admin/users", headers=admin, json={
        "user_id": "incomplete-role-user",
        "password": PASSWORD,
        "client_id": world["client"]["A"],
        "role": "requester",
    })
    assert incomplete.status_code == 422


def test_admin_can_update_an_active_engagement_role(api):
    world = build_world(api)
    grant_id = world["grant_id"]["rev-a"]

    denied = api.patch(
        f"/admin/engagement-roles/{grant_id}",
        headers=bearer("mgr-a"),
        json={"role": "requester"},
    )
    assert denied.status_code == 403
    assert denied.headers.get("X-Correlation-ID")

    updated = api.patch(
        f"/admin/engagement-roles/{grant_id}",
        headers=bearer(ADMIN),
        json={"role": "requester"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["role"] == "requester"
    assert updated.headers.get("X-Correlation-ID")

    me = api.get("/me", headers=bearer("rev-a"))
    assert me.status_code == 200, me.text
    assert any("requester" in item["roles"] for item in me.json()["engagements"])
