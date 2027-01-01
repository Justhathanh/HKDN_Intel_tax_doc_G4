import uuid

from app.db import SessionLocal
from app.models import Submission, UserAccount, UserCredential, UserEngagementRole
from tests.authz_world import bearer, build_world, upload


def _rejected_upload(api, world):
    response = upload(
        api,
        "req-a",
        world["batch_a1"],
        "unsupported-file.exe",
        b"not a supported invoice",
    )
    assert response.status_code == 415, response.text
    return response.json()["submission_id"]


def test_deleted_submission_can_be_restored_by_its_deleter(api):
    world = build_world(api)
    submission_id = _rejected_upload(api, world)

    deleted = api.delete(f"/submissions/{submission_id}", headers=bearer("req-a"))
    assert deleted.status_code == 204

    trash = api.get("/trash", headers=bearer("req-a"))
    assert trash.status_code == 200
    assert trash.json()["total"] == 1
    assert trash.json()["items"][0]["id"] == submission_id
    with SessionLocal() as db:
        submission = db.get(Submission, submission_id)
        assert submission.deleted_at is not None
        assert submission.deleted_by == "req-a"

    assert submission_id not in api.get(
        f"/batches/{world['batch_a1']}/manifest", headers=bearer("req-a")
    ).text
    assert submission_id not in api.get(
        "/submissions", headers=bearer("req-a")
    ).text

    assert api.get("/trash", headers=bearer("req-a2")).json()["total"] == 0
    assert api.post(
        f"/trash/submissions/{submission_id}/restore", headers=bearer("req-a2")
    ).status_code == 404
    assert api.delete(
        f"/trash/submissions/{submission_id}/permanent", headers=bearer("req-a")
    ).status_code == 403

    restored = api.post(
        f"/trash/submissions/{submission_id}/restore", headers=bearer("req-a")
    )
    assert restored.status_code == 204
    assert submission_id in api.get(
        f"/batches/{world['batch_a1']}/manifest", headers=bearer("req-a")
    ).text
    assert api.get("/trash", headers=bearer("req-a")).json()["total"] == 0


def test_admin_can_permanently_delete_a_trashed_submission(api):
    world = build_world(api)
    submission_id = _rejected_upload(api, world)
    assert api.delete(
        f"/submissions/{submission_id}", headers=bearer("req-a")
    ).status_code == 204

    trash = api.get("/trash", headers=bearer("admin-1"))
    assert trash.status_code == 200
    assert [item["id"] for item in trash.json()["items"]] == [submission_id]

    restored = api.post(
        f"/trash/submissions/{submission_id}/restore", headers=bearer("admin-1")
    )
    assert restored.status_code == 204
    assert api.get("/trash", headers=bearer("admin-1")).json()["total"] == 0
    assert api.delete(
        f"/submissions/{submission_id}", headers=bearer("req-a")
    ).status_code == 204

    deleted = api.delete(
        f"/trash/submissions/{submission_id}/permanent", headers=bearer("admin-1")
    )
    assert deleted.status_code == 204
    with SessionLocal() as db:
        assert db.get(Submission, submission_id) is None


def test_idempotent_upload_replay_does_not_expose_a_trashed_submission(api):
    world = build_world(api)
    key = str(uuid.uuid4())
    headers = {**bearer("req-a"), "Idempotency-Key": key}
    file = {"file": ("unsupported-file.exe", b"not a supported invoice")}

    rejected = api.post(
        f"/batches/{world['batch_a1']}/documents", files=file, headers=headers
    )
    assert rejected.status_code == 415, rejected.text
    submission_id = rejected.json()["submission_id"]
    assert api.delete(
        f"/submissions/{submission_id}", headers=bearer("req-a")
    ).status_code == 204

    replay = api.post(
        f"/batches/{world['batch_a1']}/documents", files=file, headers=headers
    )
    assert replay.status_code == 409
    assert replay.json()["error_code"] == "idempotency_key_conflict"
    assert replay.json()["submission_id"] is None


def test_admin_can_trash_restore_and_permanently_delete_an_account(api):
    world = build_world(api)
    admin = bearer("admin-1")
    user_id = "trash-account-user"
    password = "Trash-account-test-password-123!"
    created = api.post("/admin/users", headers=admin, json={
        "user_id": user_id,
        "display_name": "Trash Account User",
        "password": password,
        "client_id": world["client"]["A"],
        "engagement_id": "E1",
        "role": "requester",
    })
    assert created.status_code == 201, created.text
    notifications = api.get("/admin/notifications", headers=admin)
    assert any(item["notification_type"] == "user_created"
               for item in notifications.json()["items"])
    assert api.post("/admin/notifications/read-all", headers=admin).status_code == 200

    login = api.post("/auth/login", json={"username": user_id, "password": password})
    assert login.status_code == 200, login.text
    assert login.json()["password_change_required"] is True
    temporary_token = {"Authorization": f"Bearer {login.json()['access_token']}"}
    password = "Changed-Trash-Account-Password-2027!"
    changed = api.post("/auth/password/change", headers=temporary_token, json={"new_password": password})
    assert changed.status_code == 200, changed.text
    old_token = {"Authorization": f"Bearer {changed.json()['access_token']}"}

    assert api.delete("/admin/users/admin-1", headers=admin).status_code == 403
    trashed = api.delete(f"/admin/users/{user_id}", headers=admin)
    assert trashed.status_code == 204
    assert trashed.headers.get("X-Correlation-ID")
    notifications = api.get("/admin/notifications", headers=admin)
    assert notifications.status_code == 200
    assert notifications.json()["unread_count"] == 1
    notification = notifications.json()["items"][0]
    assert notification["notification_type"] == "user_account_trashed"
    assert notification["title"] == "Tài khoản đã được chuyển vào thùng rác"
    assert api.get("/me", headers=old_token).status_code == 401

    users = api.get("/admin/users", headers=admin)
    assert users.status_code == 200
    assert all(item["user_id"] != user_id for item in users.json()["items"])

    trash = api.get("/trash", headers=admin)
    assert trash.status_code == 200, trash.text
    item = next(item for item in trash.json()["items"] if item["user_id"] == user_id)
    assert item["item_type"] == "user_account"
    assert item["email"] is None
    assert all(item["user_id"] != user_id for item in api.get("/trash", headers=bearer("req-a")).json()["items"])
    assert api.post(f"/trash/users/{user_id}/restore", headers=bearer("req-a")).status_code == 403
    assert api.delete(f"/trash/users/{user_id}/permanent", headers=bearer("req-a")).status_code == 403

    restored = api.post(f"/trash/users/{user_id}/restore", headers=admin)
    assert restored.status_code == 204
    assert restored.headers.get("X-Correlation-ID")
    assert api.get("/me", headers=old_token).status_code == 401
    fresh_login = api.post("/auth/login", json={"username": user_id, "password": password})
    assert fresh_login.status_code == 200, fresh_login.text
    fresh_token = {"Authorization": f"Bearer {fresh_login.json()['access_token']}"}
    profile = api.get("/me", headers=fresh_token)
    assert profile.status_code == 200, profile.text
    assert profile.json()["engagements"][0]["roles"] == ["requester"]

    assert api.delete(f"/admin/users/{user_id}", headers=admin).status_code == 204
    purged = api.delete(f"/trash/users/{user_id}/permanent", headers=admin)
    assert purged.status_code == 204
    notifications = api.get("/admin/notifications", headers=admin)
    assert any(item["notification_type"] == "user_permanently_deleted"
               for item in notifications.json()["items"])
    with SessionLocal() as db:
        assert db.get(UserAccount, user_id) is None
        assert db.get(UserCredential, user_id) is None
        assert db.query(UserEngagementRole).filter_by(user_id=user_id).count() == 0
