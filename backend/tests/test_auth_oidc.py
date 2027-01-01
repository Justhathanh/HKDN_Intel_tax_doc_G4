"""Chế độ Keycloak / OIDC: token RS256 xác minh qua JWKS, danh tính là tên đăng nhập (G4T-94).

Dựng một máy chủ JWKS cục bộ với khóa RSA sinh trong test (không dùng khóa hay tài khoản thật nào).
"""
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import auth
from app.db import SessionLocal
from app.models import UserSystemRole

ISSUER = "http://localhost:8080/realms/thtax"
AUDIENCE = "thtax-api"


def _keypair(kid: str):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return key, jwk


@pytest.fixture()
def oidc(monkeypatch):
    key, jwk = _keypair("kid-test")
    body = json.dumps({"keys": [jwk]}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("AUTH_JWKS_URL", f"http://127.0.0.1:{server.server_port}/certs")
    monkeypatch.setenv("AUTH_ISSUER", ISSUER)
    monkeypatch.setenv("AUTH_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("AUTH_USER_CLAIM", "preferred_username")
    monkeypatch.setenv("AUTH_DEV_LOGIN", "1")  # phải bị bỏ qua khi đã dùng Keycloak
    monkeypatch.setattr(auth, "_jwks_client", None)

    def token(key_=key, kid="kid-test", **overrides):
        now = datetime.now(timezone.utc)
        claims = {"sub": "5f1c7d1e-0000-4000-8000-000000000001", "preferred_username": "an.reviewer",
                  "iss": ISSUER, "aud": [AUDIENCE, "account"], "iat": now, "exp": now + timedelta(minutes=5),
                  "azp": "thtax-web", "typ": "Bearer"}
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return {"Authorization": "Bearer " + jwt.encode(claims, key_, algorithm="RS256", headers={"kid": kid})}

    yield token
    server.shutdown()


def test_keycloak_token_identifies_user_by_username(api, oidc):
    me = api.get("/me", headers=oidc())
    assert me.status_code == 200, me.text
    assert me.json()["user_id"] == "an.reviewer"


def test_roles_are_granted_by_username(api, oidc):
    with SessionLocal() as db:
        db.add(UserSystemRole(user_id="an.admin", role="administrator", granted_by="test-setup"))
        db.commit()
    me = api.get("/me", headers=oidc(preferred_username="an.admin")).json()
    assert me["system_roles"] == ["administrator"]


@pytest.mark.parametrize("bad", [
    {"iss": "http://localhost:8080/realms/khac"},
    {"aud": "account"},
    {"exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
    {"preferred_username": None},
])
def test_invalid_keycloak_tokens_are_rejected(api, oidc, bad):
    r = api.get("/me", headers=oidc(**bad))
    assert (r.status_code, r.json()["error_code"]) == (401, "unauthenticated")


def test_token_signed_by_other_key_is_rejected(api, oidc):
    other, _ = _keypair("kid-test")
    r = api.get("/me", headers=oidc(key_=other))
    assert r.status_code == 401
    r = api.get("/me", headers=oidc(kid="kid-khong-co"))
    assert r.status_code == 401


def test_dev_token_is_rejected_and_disabled_in_keycloak_mode(api, oidc, monkeypatch):
    hs = jwt.encode({"sub": "x", "preferred_username": "x", "iss": ISSUER, "aud": AUDIENCE,
                     "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
                    "test-only-signing-key-not-a-secret-0001", algorithm="HS256")
    assert api.get("/me", headers={"Authorization": f"Bearer {hs}"}).status_code == 401
    assert api.post("/auth/dev-token", json={"user_id": "x"}).status_code == 404


def test_dev_token_uses_configured_user_claim(monkeypatch):
    monkeypatch.delenv("AUTH_JWKS_URL", raising=False)
    monkeypatch.setenv("AUTH_JWT_SECRET", "test-only-signing-key-not-a-secret-0001")
    monkeypatch.setenv("AUTH_ISSUER", ISSUER)
    monkeypatch.setenv("AUTH_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("AUTH_USER_CLAIM", "preferred_username")

    token = auth.issue_dev_token("test.admin")

    assert auth.verify_token(token) == "test.admin"


def test_auth_config_tells_frontend_how_to_login(api, oidc, monkeypatch):
    cfg = api.get("/auth/config").json()
    assert cfg == {"mode": "oidc", "issuer": ISSUER, "client_id": "thtax-web", "audience": AUDIENCE}
    monkeypatch.delenv("AUTH_JWKS_URL")
    assert api.get("/auth/config").json()["mode"] == "password"
    monkeypatch.delenv("AUTH_DEV_LOGIN")
    assert api.get("/auth/config").json()["mode"] == "password"
