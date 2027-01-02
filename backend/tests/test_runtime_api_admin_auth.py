"""Runtime validation of authentication and administrator APIs on the current main branch."""

from app.db import SessionLocal
from app.models import UserAccount, UserCredential
from app.passwords import hash_password
from tests.authz_world import ADMIN, bearer, build_world


def test_admin_auth_client_entity_engagement_and_role_lifecycle(api, monkeypatch):
    world = build_world(api)
    monkeypatch.setenv("AUTH_DEV_LOGIN", "1")
    monkeypatch.setenv("AUTH_DEV_USERS", ADMIN)

    assert api.get("/health").status_code == 200
    assert api.get("/auth/config").json()["mode"] == "password"
    token_response = api.post("/auth/dev-token", json={"user_id": ADMIN})
    assert token_response.status_code == 200, token_response.text
    admin_token = {"Authorization": f"Bearer {token_response.json()['access_token']}"}

    client = api.post("/clients", headers=admin_token,
                      json={"name": "Công ty TNHH Kiểm thử Minh An", "tax_id": "0700001234"})
    assert client.status_code == 201, client.text
    client_id = client.json()["id"]

    entity = api.post(f"/clients/{client_id}/entities", headers=admin_token, json={
        "tax_id": "0700001235",
        "legal_name": "Công ty TNHH Kiểm thử Minh An - Chi nhánh 1",
        "address": "Phường Minh Khai, Hà Nội",
        "representative_name": "Nguyễn Minh An",
    })
    assert entity.status_code == 201, entity.text
    assert entity.json()["representative_name"] == "Nguyễn Minh An"

    engagement = api.post("/admin/engagements", headers=admin_token,
                          json={"client_id": client_id, "code": "E2E-2026"})
    assert engagement.status_code == 201, engagement.text

    with SessionLocal() as db:
        db.add(UserAccount(user_id="requester-qa", display_name="Requester QA", is_active=True))
        db.commit()

    grant = api.post("/admin/engagement-roles", headers=admin_token, json={
        "user_id": "requester-qa",
        "client_id": client_id,
        "engagement_id": "E2E-2026",
        "role": "requester",
    })
    assert grant.status_code == 201, grant.text
    grant_id = grant.json()["id"]
    assert api.get(f"/admin/engagement-roles?client_id={client_id}",
                   headers=admin_token).status_code == 200
    assert api.get("/me", headers=bearer("requester-qa")).status_code == 200
    assert api.get("/clients", headers=bearer("requester-qa")).status_code == 200

    revoked = api.delete(f"/admin/engagement-roles/{grant_id}", headers=admin_token)
    assert revoked.status_code == 204
    history = api.get(f"/admin/engagement-roles?client_id={client_id}&include_revoked=true",
                      headers=admin_token)
    assert history.status_code == 200
    assert next(row for row in history.json() if row["id"] == grant_id)["revoked_at"]

    with SessionLocal() as db:
        db.add(UserCredential(user_id="req-a", password_hash=hash_password("Synthetic-QA-2026!")))
        db.commit()
    login = api.post("/auth/login", json={"username": "req-a", "password": "Synthetic-QA-2026!"})
    assert login.status_code == 200, login.text
    assert api.get("/me", headers={
        "Authorization": f"Bearer {login.json()['access_token']}"
    }).status_code == 200

    assert api.post("/clients", json={"name": "Không có quyền", "tax_id": "0700009999"},
                    headers=bearer("requester-qa")).status_code == 403
    assert api.get("/retry-policy", headers=bearer(ADMIN)).status_code == 200
    assert world["client"]["A"]
