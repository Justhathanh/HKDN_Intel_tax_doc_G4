import pytest
from tests.authz_world import ADMIN, bearer, build_world


@pytest.fixture()
def world(api):
    return build_world(api)


def test_g4t108_admin_dashboard_aggregate_only(api, world):
    response = api.get("/admin/dashboard", headers=bearer(ADMIN))
    assert response.status_code == 200

    data = response.json()

    assert set(data) == {
        "total_documents",
        "total_batches",
        "total_engagements",
        "processed_documents",
        "failed_documents",
        "failed_jobs",
        "retry_jobs",
        "document_status",
        "job_status",
        "trend",
        "timezone",
    }

    assert data["total_documents"] > 0
    assert data["total_engagements"] > 0
    assert len(data["trend"]) == 7

    for day in data["trend"]:
        assert set(day) == {
            "date", "received", "succeeded_jobs",
            "failed_jobs", "retries"
        }


@pytest.mark.parametrize("user", ["req-a", "rev-a", "mgr-a"])
def test_g4t108_non_admin_dashboard_denied(api, world, user):
    response = api.get("/admin/dashboard", headers=bearer(user))
    assert response.status_code == 403


@pytest.mark.parametrize("suffix", ["", "/original", "/extraction", "/review"])
def test_admin_document_content_available_across_roles(api, world, suffix):
    doc_id = world["doc_req_a"]
    path = f"/documents/{doc_id}{suffix}"

    allowed = api.get(path, headers=bearer("rev-a"))
    assert allowed.status_code == 200

    available = api.get(path, headers=bearer(ADMIN))
    assert available.status_code == 200, available.text
