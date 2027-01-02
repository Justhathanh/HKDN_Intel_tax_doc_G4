import json
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from app import google_oauth
from app.db import SessionLocal
from app.models import GoogleSheetsConnection
from tests.authz_world import bearer, build_world


@pytest.fixture
def oauth(monkeypatch):
    key = Fernet.generate_key()
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("GOOGLE_OAUTH_ENCRYPTION_KEY", key.decode())
    monkeypatch.delenv("GOOGLE_SHEETS_MOCK", raising=False)
    return Fernet(key)


def start(api, user):
    response = api.post("/google-sheets/connect", headers=bearer(user))
    assert response.status_code == 200, response.text
    return response.json()


def complete(api, user, state):
    return api.post("/google-sheets/callback", headers=bearer(user), json={"code": "test-code", "state": state})


def test_oauth_link_identity_and_isolation(api, oauth, monkeypatch):
    build_world(api)
    assert api.get("/google-sheets/connection", headers=bearer("rev-a")).status_code == 403
    a = start(api, "req-a")
    query = parse_qs(urlparse(a["authorization_url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["access_type"] == ["offline"]
    assert query["redirect_uri"] == ["http://localhost:5173/exports"]
    nonce = json.loads(oauth.decrypt(a["state"].encode()))["nonce"]
    monkeypatch.setattr(google_oauth, "_exchange", lambda *args: (
        {"refresh_token": "secret-refresh", "scope": google_oauth.DRIVE_SCOPE},
        {"sub": "google-a", "email": "a@example.test", "email_verified": True, "nonce": nonce}))
    assert complete(api, "req-a2", a["state"]).status_code == 400
    assert complete(api, "req-b", a["state"]).status_code == 400
    assert complete(api, "req-a", "X" + a["state"][1:]).status_code == 400
    result = complete(api, "req-a", a["state"])
    assert result.status_code == 200 and result.json()["linked"]
    with SessionLocal() as db:
        record = db.get(GoogleSheetsConnection, "req-a")
        assert "secret-refresh" not in record.encrypted_refresh
        assert json.loads(oauth.decrypt(record.encrypted_refresh.encode()))["refresh"] == "secret-refresh"
    assert not api.get("/google-sheets/connection", headers=bearer("req-a2")).json()["linked"]
    b = start(api, "req-a2")
    nonce = json.loads(oauth.decrypt(b["state"].encode()))["nonce"]
    assert complete(api, "req-a2", b["state"]).status_code == 409
    assert api.delete("/google-sheets/connection", headers=bearer("req-a2")).status_code == 204
    assert not api.get("/google-sheets/connection", headers=bearer("req-b")).json()["linked"]
    assert api.delete("/google-sheets/connection", headers=bearer("req-b")).status_code == 204
    assert api.get("/google-sheets/connection", headers=bearer("req-a")).json()["linked"]
    assert api.delete("/google-sheets/connection", headers=bearer("req-a")).status_code == 204
    assert not api.get("/google-sheets/connection", headers=bearer("req-a")).json()["linked"]


def test_invalid_google_identity_rejected(api, oauth, monkeypatch):
    build_world(api)
    a = start(api, "req-a")
    monkeypatch.setattr(google_oauth, "_exchange", lambda *args: (
        {"refresh_token": "secret", "scope": google_oauth.DRIVE_SCOPE},
        {"sub": "google-a", "email": "a@example.test", "email_verified": True, "nonce": "wrong"}))
    assert complete(api, "req-a", a["state"]).status_code == 400
    assert not api.get("/google-sheets/connection", headers=bearer("req-a")).json()["linked"]



@pytest.mark.parametrize("method,path,body", [
    ("GET", "/google-sheets/connection", None),
    ("POST", "/google-sheets/connect", None),
    ("POST", "/google-sheets/callback", {"code": "dummy", "state": "dummy"}),
    ("DELETE", "/google-sheets/connection", None),
])
def test_oauth_routes_require_authentication(api, method, path, body):
    kwargs = {"json": body} if body is not None else {}
    assert api.request(method, path, **kwargs).status_code == 401


def test_oauth_export_permission(api, oauth):
    build_world(api)
    reviewer = bearer("rev-a")
    assert api.get("/google-sheets/connection", headers=reviewer).status_code == 403
    assert api.post("/google-sheets/connect", headers=reviewer).status_code == 403
    assert api.post("/google-sheets/callback", headers=reviewer,
                    json={"code": "dummy", "state": "dummy"}).status_code == 403
    # An account without export permission can still revoke its own grant.
    assert api.delete("/google-sheets/connection", headers=reviewer).status_code == 204
