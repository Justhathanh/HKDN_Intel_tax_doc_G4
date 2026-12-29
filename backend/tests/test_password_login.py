"""Đăng nhập bằng tài khoản + mật khẩu (POST /auth/login) và lịch sử tiếp nhận GET /submissions (G4T-94).

Mật khẩu trong test là chuỗi thử nghiệm sinh trong file này, không phải mật khẩu thật của ai.
"""
import pytest

from app.db import SessionLocal
from app.models import UserCredential
from app.passwords import hash_password
from tests.authz_world import ADMIN, bearer, build_world

PASSWORD = "Thu-nghiem-dang-nhap-2026"


def _login(api, username, password=PASSWORD):
    return api.post("/auth/login", json={"username": username, "password": password})


def _err(r):
    return r.status_code, r.json().get("error_code")


@pytest.fixture()
def world(api):
    w = build_world(api)
    with SessionLocal() as db:
        for user in ("req-a", "rev-a", ADMIN, "khong-co-role"):
            db.add(UserCredential(user_id=user, password_hash=hash_password(PASSWORD)))
        db.commit()
    return w


# ---------- /auth/login ----------

def test_correct_password_returns_token_for_that_user(api, world):
    r = _login(api, "req-a")
    assert r.status_code == 200 and r.json()["token_type"] == "Bearer"
    assert r.json()["password_change_required"] is False
    me = api.get("/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["user_id"] == "req-a" and me["engagements"][0]["roles"] == ["requester"]


def test_failures_look_identical(api, world):
    """Sai mật khẩu, không có tài khoản, có tài khoản nhưng chưa có role: cùng một câu trả lời."""
    answers = {_err(_login(api, "req-a", "Sai-mat-khau-2026")), _err(_login(api, "khong-ton-tai")),
               _err(_login(api, "khong-co-role"))}
    assert answers == {(401, "invalid_credentials")}


def test_account_locks_after_five_failures(api, world):
    for _ in range(5):
        assert _login(api, "rev-a", "Sai-mat-khau-2026").status_code == 401
    assert _err(_login(api, "rev-a")) == (401, "invalid_credentials")  # đúng mật khẩu vẫn bị chặn khi đang khóa
    assert _login(api, "req-a").status_code == 200  # tài khoản khác không bị ảnh hưởng


def test_admin_deactivation_blocks_login_and_revokes_existing_session(api, world):
    admin = bearer(ADMIN)
    login = _login(api, "req-a")
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    locked = api.patch(
        "/admin/users/req-a/status",
        headers=admin,
        json={"is_active": False},
    )

    assert locked.status_code == 200
    assert locked.json()["is_active"] is False
    assert _err(_login(api, "req-a")) == (401, "invalid_credentials")
    assert api.get("/me", headers=headers).status_code == 401

    unlocked = api.patch(
        "/admin/users/req-a/status",
        headers=admin,
        json={"is_active": True},
    )
    assert unlocked.status_code == 200
    assert _login(api, "req-a").status_code == 200


def test_success_resets_failed_attempts(api, world):
    for _ in range(4):
        _login(api, "rev-a", "Sai-mat-khau-2026")
    assert _login(api, "rev-a").status_code == 200
    with SessionLocal() as db:
        assert db.get(UserCredential, "rev-a").failed_attempts == 0


def test_inactive_account_cannot_login(api, world):
    with SessionLocal() as db:
        db.get(UserCredential, "req-a").is_active = False
        db.commit()
    assert _err(_login(api, "req-a")) == (401, "invalid_credentials")


def test_revoked_role_blocks_login(api, world):
    admin = bearer(ADMIN)
    assert api.delete(f"/admin/engagement-roles/{world['grant_id']['rev-a']}", headers=admin).status_code == 204
    assert _err(_login(api, "rev-a")) == (401, "invalid_credentials")


def test_password_is_stored_hashed(api, world):
    with SessionLocal() as db:
        stored = db.get(UserCredential, "req-a").password_hash
    assert PASSWORD not in stored and stored.startswith("$argon2")


def test_login_disabled_in_keycloak_mode(api, world, monkeypatch):
    monkeypatch.setenv("AUTH_JWKS_URL", "http://127.0.0.1:9/certs")
    assert _login(api, "req-a").status_code == 404
    assert api.get("/auth/config").json()["mode"] == "oidc"


@pytest.mark.parametrize("secret", ["", "ngan-qua", "dev_only_change_me_signing_key_0001",
                                    "change_this_to_a_random_secret_at_least_32_chars"])
def test_login_refused_without_a_private_signing_key(api, world, monkeypatch, secret):
    """Khóa trống, quá ngắn, hoặc là giá trị mẫu công khai trong repo: không cấp token, không lỗi 500."""
    monkeypatch.setenv("AUTH_JWT_SECRET", secret)
    assert _login(api, "req-a").status_code == 404
    assert api.get("/auth/config").json()["mode"] == "none"


def test_auth_config_reports_password_mode(api, world):
    assert api.get("/auth/config").json()["mode"] == "password"


# ---------- /submissions ----------

def _submission_docs(api, user):
    body = api.get("/submissions", headers=bearer(user)).json()
    return body["total"], {i["document_id"] for i in body["items"]}


def test_requester_sees_only_own_submissions(api, world):
    total, docs = _submission_docs(api, "req-a")
    assert docs == {world["doc_req_a"], world["doc_dlq"]} and total == 2
    total, docs = _submission_docs(api, "req-a2")
    assert docs == {world["doc_req_a2"]} and total == 1


def test_reviewer_sees_no_other_users_submission_history(api, world):
    _, docs = _submission_docs(api, "rev-a")
    assert docs == set()

    _, docs_e2 = _submission_docs(api, "rev-a-e2")
    assert docs_e2 == set()


def test_other_client_and_admin_see_no_submission_history(api, world):
    _, docs = _submission_docs(api, "mgr-b")
    assert docs == set()

    assert api.get("/submissions", headers=bearer(ADMIN)).json()["total"] == 0
    assert api.get(
        "/submissions", headers=bearer("khong-co-role")
    ).json()["total"] == 0


def test_submissions_paging_counts_only_visible_rows(api, world):
    body = api.get("/submissions?limit=1&offset=0", headers=bearer("req-a")).json()
    assert body["total"] == 2 and len(body["items"]) == 1
