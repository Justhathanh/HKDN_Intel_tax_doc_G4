import re
from datetime import datetime, timedelta, timezone

import pytest

from app.db import SessionLocal
from app.models import (
    Client,
    Engagement,
    PasswordResetRequest,
    UserAccount,
    UserCredential,
    UserEngagementRole,
    UserSystemRole,
)
from app.passwords import hash_password, verify_password
from tests.authz_world import ADMIN, bearer

OLD_PASSWORD = "old-password-for-reset-test"
NEW_PASSWORD = "new-password-for-reset-test"


@pytest.fixture()
def reset_world(api, monkeypatch):
    monkeypatch.setenv("SMTP_USER", "sender@example.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "test-app-password")
    client = Client(name="Reset Test Client", tax_id="1234567890")
    with SessionLocal() as db:
        db.add(UserAccount(user_id=ADMIN, display_name="Admin", email="admin@example.com"))
        db.add(UserSystemRole(user_id=ADMIN, role="administrator", granted_by="test"))
        db.add(UserCredential(user_id=ADMIN, password_hash=hash_password("admin-reset-test-password")))
        db.add(client)
        db.flush()
        db.add(Engagement(client_id=client.id, code="RESET"))
        db.add(UserAccount(user_id="employee", display_name="Employee", email="employee@example.com"))
        db.add(UserCredential(user_id="employee", password_hash=hash_password(OLD_PASSWORD)))
        db.add(UserEngagementRole(
            user_id="employee",
            client_id=client.id,
            engagement_id="RESET",
            role="requester",
            granted_by=ADMIN,
        ))
        db.commit()
    return api


def _request_reset(api, username="employee"):
    return api.post("/auth/password-reset/requests", json={"username": username})


def _token_from_email(sent):
    return re.search(r"\n([A-Za-z0-9_-]{43})\n", sent[0][2]).group(1)


def test_reset_request_is_generic_and_emails_single_use_code(reset_world, monkeypatch):
    sent = []
    monkeypatch.setattr("app.password_reset_api.send_email", lambda *message: sent.append(message))

    unknown = _request_reset(reset_world, "not-a-user")
    valid = _request_reset(reset_world)
    admin = _request_reset(reset_world, ADMIN)

    assert unknown.status_code == valid.status_code == admin.status_code == 202
    assert unknown.json() == valid.json() == admin.json()
    assert len(sent) == 1
    assert sent[0][0] == "employee@example.com"
    assert "mật khẩu tạm thời" not in sent[0][2].lower()
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", _token_from_email(sent))
    assert reset_world.get("/admin/password-reset-requests", headers=bearer(ADMIN)).status_code == 404


def test_reset_request_requires_smtp_configuration(reset_world, monkeypatch):
    monkeypatch.delenv("SMTP_APP_PASSWORD")

    response = _request_reset(reset_world)

    assert response.status_code == 503
    assert response.json()["error_code"] == "email_service_unavailable"


def test_email_code_resets_password_invalidates_sessions_and_notifies_admin(reset_world, monkeypatch):
    sent = []
    monkeypatch.setattr("app.password_reset_api.send_email", lambda *message: sent.append(message))
    old_login = reset_world.post("/auth/login", json={
        "username": "employee",
        "password": OLD_PASSWORD,
    })
    assert old_login.status_code == 200
    assert _request_reset(reset_world).status_code == 202
    token = _token_from_email(sent)

    confirmed = reset_world.post("/auth/password-reset/confirm", json={
        "username": "employee",
        "token": token,
        "new_password": NEW_PASSWORD,
    })

    assert confirmed.status_code == 200
    assert confirmed.json()["email_notification_sent"] is True
    assert sent[-1][0] == "employee@example.com"
    assert NEW_PASSWORD not in sent[-1][2]
    stale_session = reset_world.get("/me", headers={
        "Authorization": f"Bearer {old_login.json()['access_token']}",
    })
    assert stale_session.status_code == 401
    assert reset_world.post("/auth/login", json={
        "username": "employee",
        "password": OLD_PASSWORD,
    }).status_code == 401
    new_login = reset_world.post("/auth/login", json={
        "username": "employee",
        "password": NEW_PASSWORD,
    })
    assert new_login.status_code == 200
    assert new_login.json()["password_change_required"] is False
    with SessionLocal() as db:
        credential = db.get(UserCredential, "employee")
        reset = db.query(PasswordResetRequest).filter_by(user_id="employee").one()
        assert credential.must_change_password is False
        assert verify_password(NEW_PASSWORD, credential.password_hash)
        assert reset.status == "completed"
        assert reset.token_hash is None

    count = reset_world.get("/admin/notifications/count", headers=bearer(ADMIN))
    listing = reset_world.get("/admin/notifications", headers=bearer(ADMIN))
    assert count.status_code == listing.status_code == 200
    assert count.json()["unread_count"] == 1
    assert listing.json()["unread_count"] == 1
    assert listing.json()["items"][0]["notification_type"] == "password_reset_completed"
    marked = reset_world.post("/admin/notifications/read-all", headers=bearer(ADMIN))
    assert marked.status_code == 200 and marked.json()["unread_count"] == 0
    assert reset_world.get("/admin/notifications/count", headers=bearer(ADMIN)).json()["unread_count"] == 0
    employee_headers = {"Authorization": f"Bearer {new_login.json()['access_token']}"}
    assert reset_world.get("/admin/notifications/count", headers=employee_headers).status_code == 403

    reused = reset_world.post("/auth/password-reset/confirm", json={
        "username": "employee",
        "token": token,
        "new_password": "another-new-password",
    })
    assert reused.status_code == 400
    assert reused.json()["error_code"] == "invalid_reset_token"


def test_reset_code_expires_and_is_invalidated_after_five_wrong_attempts(reset_world, monkeypatch):
    sent = []
    monkeypatch.setattr("app.password_reset_api.send_email", lambda *message: sent.append(message))
    assert _request_reset(reset_world).status_code == 202
    token = _token_from_email(sent)

    for _ in range(5):
        response = reset_world.post("/auth/password-reset/confirm", json={
            "username": "employee",
            "token": "x" * 43,
            "new_password": NEW_PASSWORD,
        })
        assert response.status_code == 400
    invalidated = reset_world.post("/auth/password-reset/confirm", json={
        "username": "employee",
        "token": token,
        "new_password": NEW_PASSWORD,
    })
    assert invalidated.status_code == 400
    with SessionLocal() as db:
        reset = db.query(PasswordResetRequest).filter_by(user_id="employee").one()
        assert reset.status == "expired"
        assert reset.token_attempts == 5


def test_expired_code_cannot_change_password(reset_world, monkeypatch):
    sent = []
    monkeypatch.setattr("app.password_reset_api.send_email", lambda *message: sent.append(message))
    assert _request_reset(reset_world).status_code == 202
    token = _token_from_email(sent)
    with SessionLocal() as db:
        reset = db.query(PasswordResetRequest).filter_by(user_id="employee").one()
        reset.token_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    response = reset_world.post("/auth/password-reset/confirm", json={
        "username": "employee",
        "token": token,
        "new_password": NEW_PASSWORD,
    })

    assert response.status_code == 400
    assert reset_world.post("/auth/login", json={
        "username": "employee",
        "password": OLD_PASSWORD,
    }).status_code == 200


def test_delivery_failure_keeps_existing_password_and_does_not_expose_account_state(reset_world, monkeypatch):
    def fail_delivery(recipient, subject, body):
        raise RuntimeError("mail unavailable")

    monkeypatch.setattr("app.password_reset_api.send_email", fail_delivery)

    unknown = _request_reset(reset_world, "not-a-user")
    eligible = _request_reset(reset_world)

    assert unknown.status_code == eligible.status_code == 202
    assert unknown.json() == eligible.json()
    assert reset_world.post("/auth/login", json={
        "username": "employee",
        "password": OLD_PASSWORD,
    }).status_code == 200
    with SessionLocal() as db:
        reset = db.query(PasswordResetRequest).filter_by(user_id="employee").one()
        assert reset.status == "notification_failed"
        assert reset.token_hash is None
