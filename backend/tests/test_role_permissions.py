"""Phân quyền theo role và engagement trong cùng một khách hàng (G4T-94, ma trận quyền PO 06/12).

Dữ liệu dựng ở tests/authz_world.py bằng API thật, token thật; hóa đơn từ dataset chính thức G4T-42.
"""
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from tests.authz_world import ADMIN, INVOICE_1, GROUND_TRUTH, bearer, build_world, invoice, upload


@pytest.fixture()
def world(api):
    return build_world(api)


def _status(r):
    return r.status_code, r.json().get("error_code") if r.status_code >= 400 else None


# ---------- Requester ----------

def test_requester_sees_only_own_documents(api, world):
    w = world
    assert api.get(f"/documents/{w['doc_req_a']}", headers=bearer("req-a")).status_code == 200
    assert api.get(f"/documents/{w['doc_req_a2']}", headers=bearer("req-a")).status_code == 404
    assert api.get(f"/documents/{w['doc_req_a2']}/jobs", headers=bearer("req-a")).status_code == 404
    other_job = api.get(f"/documents/{w['doc_req_a2']}/jobs", headers=bearer("req-a2")).json()["latest"]["job_id"]
    assert api.get(f"/jobs/{other_job}", headers=bearer("req-a")).status_code == 404


def test_requester_manifest_only_lists_own_submissions(api, world):
    w = world
    mine = api.get(f"/batches/{w['batch_a1']}/manifest", headers=bearer("req-a2")).json()
    assert {i["document_id"] for i in mine["items"]} == {w["doc_req_a2"]}
    assert mine["submissions"] == 1 and sum(mine["by_outcome"].values()) == 1
    full = api.get(f"/batches/{w['batch_a1']}/manifest", headers=bearer("rev-a")).json()
    assert {w["doc_req_a"], w["doc_req_a2"], w["doc_dlq"]} <= {i["document_id"] for i in full["items"]}


def test_requester_can_create_batch_and_upload_but_not_retry(api, world):
    w = world
    r = api.post("/batches", json={"client_id": w["client"]["A"], "engagement_id": "E1"}, headers=bearer("req-a"))
    assert r.status_code == 201
    assert _status(api.post(f"/jobs/{w['job_dlq']}/retry", headers=bearer("req-a"))) == (403, "forbidden")


def test_dead_letter_list_follows_document_visibility(api, world):
    w = world
    ids = lambda user: {i["job_id"] for i in api.get("/jobs/dead-letter", headers=bearer(user)).json()["items"]}  # noqa: E731
    assert w["job_dlq"] in ids("req-a")       # do chính mình gửi
    assert w["job_dlq"] not in ids("req-a2")  # requester khác cùng engagement
    assert w["job_dlq"] in ids("rev-a")
    assert w["job_dlq"] not in ids("rev-a-e2")  # cùng khách hàng, engagement khác


# ---------- Reviewer ----------

def test_reviewer_reads_engagement_but_cannot_retry_or_create_batch(api, world):
    w = world
    for doc in (w["doc_req_a"], w["doc_req_a2"]):
        assert api.get(f"/documents/{doc}", headers=bearer("rev-a")).status_code == 200
    assert _status(api.post(f"/jobs/{w['job_dlq']}/retry", headers=bearer("rev-a"))) == (403, "forbidden")
    r = api.post("/batches", json={"client_id": w["client"]["A"], "engagement_id": "E1"}, headers=bearer("rev-a"))
    assert _status(r) == (403, "forbidden")
    assert _status(upload(api, "rev-a", w["batch_a1"], "kiem_tra.xml", b"<kiem-tra/>")) == (403, "forbidden")


def test_reviewer_of_other_engagement_in_same_client_sees_nothing(api, world):
    w = world
    assert api.get(f"/documents/{w['doc_req_a']}", headers=bearer("rev-a-e2")).status_code == 404
    assert api.get(f"/batches/{w['batch_a1']}/manifest", headers=bearer("rev-a-e2")).status_code == 404
    r = api.post("/batches", json={"client_id": w["client"]["A"], "engagement_id": "E1"}, headers=bearer("rev-a-e2"))
    assert r.status_code == 404


# ---------- Engagement manager ----------

def test_manager_retries_only_inside_own_engagement(api, world):
    w = world
    assert api.post(f"/jobs/{w['job_dlq']}/retry", headers=bearer("mgr-a-e2")).status_code == 404
    assert api.post(f"/jobs/{w['job_dlq']}/retry", headers=bearer("mgr-b")).status_code == 404
    assert api.post(f"/jobs/{w['job_dlq']}/retry", headers=bearer("mgr-a")).status_code == 201


def test_duplicate_file_is_shared_but_each_engagement_keeps_its_own_view(api, world):
    """File trùng hash trong cùng khách hàng dùng chung bản lưu; quyền vẫn tách theo engagement."""
    w = world
    r = upload(api, "mgr-a-e2", w["batch_a2"], INVOICE_1, invoice(INVOICE_1))
    assert r.status_code == 200 and r.json()["document_id"] == w["doc_req_a"]
    assert api.get(f"/documents/{w['doc_req_a']}", headers=bearer("rev-a-e2")).status_code == 200
    # Engagement E2 vẫn không xem được lô và các hồ sơ khác của E1
    assert api.get(f"/batches/{w['batch_a1']}/manifest", headers=bearer("rev-a-e2")).status_code == 404
    assert api.get(f"/documents/{w['doc_req_a2']}", headers=bearer("rev-a-e2")).status_code == 404
    e2 = api.get(f"/batches/{w['batch_a2']}/manifest", headers=bearer("rev-a-e2")).json()
    assert [i["document_id"] for i in e2["items"]] == [w["doc_req_a"]]


# ---------- Administrator ----------

def test_only_administrator_creates_clients_and_engagements(api, world):
    w = world
    body = {"name": "Khach hang C", "tax_id": GROUND_TRUTH[INVOICE_1]["client_tax_id"]}
    assert _status(api.post("/clients", json=body, headers=bearer("mgr-a"))) == (403, "forbidden")
    assert api.post("/clients", json=body, headers=bearer(ADMIN)).status_code == 201
    eng = {"client_id": w["client"]["A"], "code": "E9"}
    assert _status(api.post("/admin/engagements", json=eng, headers=bearer("mgr-a"))) == (403, "forbidden")
    assert api.post("/admin/engagements", json=eng, headers=bearer(ADMIN)).status_code == 201
    assert _status(api.post("/admin/engagements", json=eng, headers=bearer(ADMIN))) == (409, "engagement_exists")


def test_administrator_does_not_see_document_content_by_default(api, world):
    w = world
    assert api.get(f"/documents/{w['doc_req_a']}", headers=bearer(ADMIN)).status_code == 404
    assert api.get(f"/batches/{w['batch_a1']}/manifest", headers=bearer(ADMIN)).status_code == 404
    assert api.post(f"/jobs/{w['job_dlq']}/retry", headers=bearer(ADMIN)).status_code == 404


def test_only_administrator_adds_tax_entities(api, world):
    w = world
    body = {"tax_id": GROUND_TRUTH[INVOICE_1]["client_tax_id"] + "-009", "legal_name": "Chi nhanh"}
    url = f"/clients/{w['client']['A']}/entities"
    assert _status(api.post(url, json=body, headers=bearer("mgr-a"))) == (403, "forbidden")
    assert api.post(url, json=body, headers=bearer("mgr-b")).status_code == 404
    assert api.post(url, json=body, headers=bearer(ADMIN)).status_code == 201


def test_grant_and_revoke_take_effect_immediately(api, world):
    w = world
    admin = bearer(ADMIN)
    token = bearer("rev-a")  # token cấp trước khi thu hồi vẫn còn hạn
    assert api.get(f"/documents/{w['doc_req_a']}", headers=token).status_code == 200
    assert api.delete(f"/admin/engagement-roles/{w['grant_id']['rev-a']}", headers=admin).status_code == 204
    assert api.get(f"/documents/{w['doc_req_a']}", headers=token).status_code == 404
    regrant = {"user_id": "rev-a", "client_id": w["client"]["A"], "engagement_id": "E1", "role": "reviewer"}
    assert api.post("/admin/engagement-roles", json=regrant, headers=admin).status_code == 201
    assert _status(api.post("/admin/engagement-roles", json=regrant, headers=admin)) == (409, "role_already_granted")
    assert api.get(f"/documents/{w['doc_req_a']}", headers=token).status_code == 200
    history = api.get(f"/admin/engagement-roles?client_id={w['client']['A']}&include_revoked=true",
                      headers=admin).json()
    assert [g["revoked_at"] is None for g in history if g["user_id"] == "rev-a"] == [False, True]


def test_grant_validation_and_admin_only(api, world):
    w = world
    bad = {"user_id": "x", "client_id": w["client"]["A"], "engagement_id": "E1", "role": "administrator"}
    assert _status(api.post("/admin/engagement-roles", json=bad, headers=bearer(ADMIN))) == (400, "invalid_role")
    missing = {**bad, "role": "reviewer", "engagement_id": "KHONG-CO"}
    assert _status(api.post("/admin/engagement-roles", json=missing, headers=bearer(ADMIN))) == (404, "not_found")
    ok = {**bad, "role": "reviewer"}
    assert _status(api.post("/admin/engagement-roles", json=ok, headers=bearer("mgr-a"))) == (403, "forbidden")
    assert _status(api.get("/admin/engagement-roles", headers=bearer("mgr-a"))) == (403, "forbidden")
    assert _status(api.delete("/admin/engagement-roles/1", headers=bearer("mgr-a"))) == (403, "forbidden")


# ---------- /me, /clients ----------

def test_me_returns_roles_and_permissions(api, world):
    me = api.get("/me", headers=bearer("req-a")).json()
    assert me["user_id"] == "req-a" and me["system_roles"] == []
    [eng] = me["engagements"]
    assert (eng["client_name"], eng["engagement_id"], eng["roles"]) == ("Khach hang A", "E1", ["requester"])
    assert "job.retry" not in eng["permissions"] and "document.read_own" in eng["permissions"]
    admin = api.get("/me", headers=bearer(ADMIN)).json()
    assert admin["system_roles"] == ["administrator"] and admin["engagements"] == []
    assert "client.create" in admin["system_permissions"]


def test_client_list_is_scoped(api, world):
    w = world
    mine = api.get("/clients", headers=bearer("rev-a-e2")).json()
    assert [(c["id"], [e["engagement_id"] for e in c["engagements"]]) for c in mine] == [(w["client"]["A"], ["E2"])]
    assert api.get("/clients", headers=bearer("user-no-role")).json() == []
    every = api.get("/clients", headers=bearer(ADMIN)).json()
    assert {c["id"] for c in every} == set(w["client"].values())
    a = next(c for c in every if c["id"] == w["client"]["A"])
    assert [e["engagement_id"] for e in a["engagements"]] == ["E1", "E2"]


# ---------- Token ----------

def _token(**overrides) -> str:
    import os
    now = datetime.now(timezone.utc)
    claims = {"sub": "mgr-a", "iss": "thtax-dev", "aud": "thtax-api", "iat": now, "exp": now + timedelta(minutes=5)}
    claims.update(overrides)
    key = overrides.pop("_key", None) or os.environ["AUTH_JWT_SECRET"]
    claims.pop("_key", None)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="HS256")


@pytest.mark.parametrize("bad", [
    {"exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
    {"aud": "api-khac"},
    {"iss": "nguon-khac"},
    {"sub": None},
    {"_key": "khoa-khac-khong-phai-khoa-cua-he-thong-0002"},
])
def test_invalid_tokens_are_rejected(api, world, bad):
    r = api.get(f"/documents/{world['doc_req_a']}", headers={"Authorization": f"Bearer {_token(**bad)}"})
    assert _status(r) == (401, "unauthenticated")


def test_unsigned_token_is_rejected(api, world):
    token = jwt.encode({"sub": "mgr-a", "iss": "thtax-dev", "aud": "thtax-api",
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}, None, algorithm="none")
    r = api.get(f"/documents/{world['doc_req_a']}", headers={"Authorization": f"Bearer {token}"})
    assert _status(r) == (401, "unauthenticated")


def test_dev_token_endpoint_only_in_dev_mode(api, world, monkeypatch):
    assert api.post("/auth/dev-token", json={"user_id": "req-a"}).status_code == 404
    monkeypatch.setenv("AUTH_DEV_LOGIN", "1")
    monkeypatch.setenv("AUTH_DEV_USERS", "req-a")
    r = api.post("/auth/dev-token", json={"user_id": "req-a"})
    assert r.status_code == 200 and r.json()["token_type"] == "Bearer"
    me = api.get("/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.json()["user_id"] == "req-a"


def test_no_signing_key_configured_rejects_everyone(api, world, monkeypatch):
    token = bearer("mgr-a")
    monkeypatch.delenv("AUTH_JWT_SECRET")
    assert _status(api.get("/me", headers=token)) == (401, "unauthenticated")


def test_role_change_audit(api, world):
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.domain_models import AuditLog

    headers = bearer(ADMIN)
    body = {"user_id": "audit-target", "client_id": world["client"]["A"],
            "engagement_id": "E1", "role": "reviewer"}
    route = "/admin/engagement-roles"
    created = api.post(route, json=body, headers=headers)
    assert created.status_code == 201
    grant_id = created.json()["id"]
    assert api.post(route, json=body, headers=headers).status_code == 409
    revoked = api.delete(f"{route}/{grant_id}", headers=headers)
    assert revoked.status_code == 204
    assert api.delete(f"{route}/{grant_id}", headers=headers).status_code == 404
    with SessionLocal() as db:
        rows = db.scalars(select(AuditLog).where(
            AuditLog.entity_type == "user_engagement_role", AuditLog.entity_id == str(grant_id)
        )).all()
        assert len(rows) == 2
        by_action = {row.action: row for row in rows}
        for action, response, active in [("role_granted", created, True), ("role_revoked", revoked, False)]:
            row = by_action[action]
            assert row.actor == ADMIN and row.client_id == body["client_id"]
            assert row.created_at and row.correlation_id == response.headers["X-Correlation-ID"]
            assert row.after_data == {"user_id": "audit-target", "engagement_id": "E1",
                                      "role": "reviewer", "active": active, "outcome": "success"}


def test_client_created_audit(api, world):
    from uuid import UUID

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.domain_models import AuditLog

    response = api.post(
        "/clients",
        json={"name": "Audit Test Client", "tax_id": "0000000095"},
        headers=bearer(ADMIN),
    )
    assert response.status_code == 201, response.text
    client_id = response.json()["id"]
    correlation_id = response.headers["X-Correlation-ID"]
    assert str(UUID(correlation_id)) == correlation_id

    with SessionLocal() as db:
        event = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "client_created",
                AuditLog.entity_id == client_id,
            )
        ).one()

        assert event.entity_type == "client"
        assert event.client_id == client_id
        assert event.actor == ADMIN
        assert event.correlation_id == correlation_id
        assert event.created_at is not None
        assert event.before_data is None
        assert event.after_data == {"outcome": "success"}


def test_engagement_created_audit(api, world):
    from uuid import UUID

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.domain_models import AuditLog
    from app.models import Client, Engagement

    with SessionLocal() as db:
        client_id = db.scalars(select(Client.id).order_by(Client.id)).first()
        assert client_id is not None

    code = "AUDIT-G4T95"
    payload = {"client_id": client_id, "code": code}
    response = api.post("/admin/engagements", json=payload, headers=bearer(ADMIN))
    assert response.status_code == 201, response.text

    correlation_id = response.headers["X-Correlation-ID"]
    assert str(UUID(correlation_id)) == correlation_id

    duplicate = api.post("/admin/engagements", json=payload, headers=bearer(ADMIN))
    assert duplicate.status_code == 409, duplicate.text

    with SessionLocal() as db:
        assert db.get(Engagement, (client_id, code)) is not None

        events = db.scalars(
            select(AuditLog).where(
                AuditLog.client_id == client_id,
                AuditLog.action == "engagement_created",
            )
        ).all()
        matching = [
            event for event in events
            if (event.after_data or {}).get("engagement_id") == code
        ]
        assert len(matching) == 1
        event = matching[0]
        assert event.entity_type == "engagement"
        assert event.actor == ADMIN
        assert event.correlation_id == correlation_id
        assert event.after_data == {"engagement_id": code, "outcome": "success"}


def test_manual_retry_creates_one_audit_event(api, world):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.domain_models import AuditLog
    from app.models import ProcessingJob

    original_id = world["job_dlq"]
    route = f"/jobs/{original_id}/retry"
    headers = bearer("mgr-a")

    first = api.post(route, headers=headers)
    assert first.status_code == 201, first.text
    again = api.post(route, headers=headers)
    assert again.status_code == 200, again.text
    assert again.json() == first.json()

    with SessionLocal() as db:
        retry = db.scalars(
            select(ProcessingJob).where(ProcessingJob.retry_of_job_id == original_id)
        ).one()
        event = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "job_retried",
                AuditLog.entity_type == "processing_job",
                AuditLog.entity_id == retry.id,
            )
        ).one()
        assert event.client_id == world["client"]["A"]
        assert event.actor == "mgr-a"
        assert event.correlation_id == retry.correlation_id
        assert event.correlation_id == first.json()["correlation_id"]
        assert event.after_data == {"retry_of_job_id": original_id, "outcome": "success"}