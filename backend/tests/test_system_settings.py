import pytest

from app import settings_api
from tests.authz_world import ADMIN, bearer, build_world


@pytest.fixture()
def world(api):
    return build_world(api)


@pytest.fixture()
def approved(monkeypatch):
    monkeypatch.setattr(
        settings_api,
        "APPROVED_SETTINGS",
        frozenset({"max_attempts"}),
    )


def test_admin_list_settings(api, world):
    response = api.get(
        "/admin/settings",
        headers=bearer(ADMIN),
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data["settings"]) == 6
    assert all(not item["editable"] for item in data["settings"])


@pytest.mark.parametrize("user", ["req-a", "rev-a", "mgr-a"])
@pytest.mark.parametrize("path", [
    "/admin/settings",
    "/admin/settings/audit",
])
def test_non_admin_read_denied(api, world, user, path):
    response = api.get(path, headers=bearer(user))
    assert response.status_code == 403


@pytest.mark.parametrize("user", ["req-a", "rev-a", "mgr-a"])
def test_non_admin_update_denied(api, world, approved, user):
    response = api.patch(
        "/admin/settings/max_attempts",
        headers=bearer(user),
        json={"value": 5},
    )
    assert response.status_code == 403


def test_unapproved_setting_locked(api, world):
    response = api.patch(
        "/admin/settings/max_attempts",
        headers=bearer(ADMIN),
        json={"value": 5},
    )
    assert response.status_code == 403


@pytest.mark.parametrize("value", [0, 11, True, "5", 2.5])
def test_invalid_setting_rejected(api, world, approved, value):
    response = api.patch(
        "/admin/settings/max_attempts",
        headers=bearer(ADMIN),
        json={"value": value},
    )
    assert response.status_code == 422

    history = api.get(
        "/admin/settings/audit",
        headers=bearer(ADMIN),
    )
    assert history.status_code == 200
    assert history.json() == []


def test_unknown_setting_rejected(api, world):
    response = api.patch(
        "/admin/settings/unknown_setting",
        headers=bearer(ADMIN),
        json={"value": 5},
    )
    assert response.status_code == 404


def test_setting_update_and_audit(api, world, approved):
    response = api.patch(
        "/admin/settings/max_attempts",
        headers=bearer(ADMIN),
        json={"value": 5},
    )

    assert response.status_code == 200
    assert response.json()["changed"] is True
    assert response.json()["value"] == 5

    cid = response.headers["X-Correlation-ID"]

    settings = api.get(
        "/admin/settings",
        headers=bearer(ADMIN),
    ).json()

    item = next(
        item for item in settings["settings"]
        if item["key"] == "max_attempts"
    )

    assert item["value"] == 5

    history = api.get(
        "/admin/settings/audit",
        headers=bearer(ADMIN),
    ).json()

    assert len(history) == 1
    event = history[0]

    assert event["key"] == "max_attempts"
    assert event["old_value"] == 3
    assert event["new_value"] == 5
    assert event["actor"] == ADMIN
    assert event["correlation_id"] == cid
    assert event["created_at"]


def test_no_duplicate_audit_on_unchanged_value(
    api, world, approved
):
    for _ in range(2):
        response = api.patch(
            "/admin/settings/max_attempts",
            headers=bearer(ADMIN),
            json={"value": 5},
        )
        assert response.status_code == 200

    assert response.json()["changed"] is False

    history = api.get(
        "/admin/settings/audit",
        headers=bearer(ADMIN),
    ).json()

    assert len(history) == 1
