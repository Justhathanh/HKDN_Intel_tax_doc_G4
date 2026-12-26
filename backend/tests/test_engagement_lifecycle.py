"""G4T-106: Engagement Manager quản lý vòng đời engagement trong khách hàng được giao.

Dữ liệu phân quyền dựng bằng API thật (tests/authz_world.py): khách hàng A (E1, E2), khách hàng B (E1).
"""
import uuid

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.domain_models import AuditLog
from tests.authz_world import ADMIN, INVOICE_1, NEUTRAL_XML, bearer, build_world, invoice, upload


@pytest.fixture()
def world(api):
    return build_world(api)


def _eng(w, key="A", code="E1"):
    return f"/clients/{w['client'][key]}/engagements/{code}"


def _err(r):
    return r.status_code, r.json().get("error_code")


def _audit(client_id: str, action: str) -> list[AuditLog]:
    with SessionLocal() as db:
        return db.scalars(select(AuditLog).where(AuditLog.client_id == client_id, AuditLog.action == action)
                          .order_by(AuditLog.created_at)).all()


def test_em_creates_engagement_for_assigned_client(api, world):
    w = world
    a = w["client"]["A"]
    r = api.post(f"/clients/{a}/engagements", headers=bearer("mgr-a"),
                 json={"code": " E3 ", "name": "Quyết toán 2026", "fiscal_year": 2026})
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["engagement_id"], body["status"], body["created_by"]) == ("E3", "active", "mgr-a")
    assert body["created_at"] and body["name"] == "Quyết toán 2026" and body["fiscal_year"] == 2026
    # Người tạo tự quản lý engagement mới, không có role nào khác
    assert (body["my_roles"], body["can_manage"]) == (["engagement_manager"], True)
    detail = api.get(_eng(w, code="E3"), headers=bearer("mgr-a")).json()
    assert detail["my_roles"] == ["engagement_manager"]
    # Người khác trong khách hàng không tự thấy engagement mới
    assert _err(api.get(_eng(w, code="E3"), headers=bearer("rev-a"))) == (404, "not_found")
    created = _audit(a, "engagement_created")[-1]
    assert (created.actor, created.after_data["outcome"], created.after_data["by_role"]) == ("mgr-a", "success", "engagement_manager")
    grant = [g for g in _audit(a, "role_granted") if g.after_data.get("reason") == "engagement_creator"]
    assert len(grant) == 1 and grant[0].correlation_id == created.correlation_id
    # Trùng mã trong cùng khách hàng
    assert _err(api.post(f"/clients/{a}/engagements", headers=bearer("mgr-a"), json={"code": "E3"})) == (
        409, "engagement_exists")


@pytest.mark.parametrize("user,expected", [
    ("rev-a", (403, "forbidden")),        # có role trong khách hàng A nhưng không phải EM
    ("req-a", (403, "forbidden")),
    ("mgr-b", (404, "not_found")),        # EM của khách hàng khác: giống như A không tồn tại
    ("user-no-role", (404, "not_found")),
])
def test_only_em_of_that_client_creates(api, world, user, expected):
    a = world["client"]["A"]
    assert _err(api.post(f"/clients/{a}/engagements", headers=bearer(user), json={"code": "E9"})) == expected
    missing = api.post(f"/clients/{uuid.uuid4()}/engagements", headers=bearer(user), json={"code": "E9"})
    assert _err(missing) == (404, "not_found")


def test_admin_creates_without_getting_document_access(api, world):
    a = world["client"]["A"]
    r = api.post(f"/clients/{a}/engagements", headers=bearer(ADMIN), json={"code": "E7"})
    assert r.status_code == 201 and r.json()["my_roles"] == [] and r.json()["created_by"] == ADMIN
    # /admin/engagements cũ vẫn chạy và ghi người tạo
    r = api.post("/admin/engagements", headers=bearer(ADMIN), json={"client_id": a, "code": "E8", "name": "Kiểm tra"})
    assert r.status_code == 201
    assert api.get(_eng(world, code="E8"), headers=bearer(ADMIN)).json()["created_by"] == ADMIN


def test_update_within_scope(api, world):
    w = world
    r = api.patch(_eng(w), headers=bearer("mgr-a"), json={"name": "Hồ sơ thuế 2026", "description": "Quý 4"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["name"], body["description"], body["updated_by"]) == ("Hồ sơ thuế 2026", "Quý 4", "mgr-a")
    assert body["updated_at"]
    upd = _audit(w["client"]["A"], "engagement_updated")[-1]
    assert upd.after_data["fields"] == ["description", "name"] and "Quý 4" not in str(upd.after_data)  # chỉ tên trường
    # Không gửi gì thay đổi thì không ghi audit
    assert api.patch(_eng(w), headers=bearer("mgr-a"), json={"name": "Hồ sơ thuế 2026"}).status_code == 200
    assert len(_audit(w["client"]["A"], "engagement_updated")) == 1
    # Reviewer cùng engagement: thấy nhưng không sửa được
    assert api.get(_eng(w), headers=bearer("rev-a")).json()["can_manage"] is False
    assert _err(api.patch(_eng(w), headers=bearer("rev-a"), json={"name": "x"})) == (403, "forbidden")
    denied = _audit(w["client"]["A"], "engagement_updated")[-1]
    assert (denied.actor, denied.after_data["outcome"]) == ("rev-a", "denied")
    # EM của E2 (cùng khách hàng) không sửa được E1 mình không quản lý
    assert _err(api.patch(_eng(w), headers=bearer("mgr-a-e2"), json={"name": "x"})) == (404, "not_found")
    # Administrator sửa được
    assert api.patch(_eng(w), headers=bearer(ADMIN), json={"fiscal_year": 2027}).json()["fiscal_year"] == 2027


def test_cannot_reach_other_client_engagement_by_changing_id(api, world):
    """Đổi client_id trong URL sang khách hàng A: EM của B nhận 404 ở mọi thao tác, A không đổi gì."""
    w = world
    before = api.get(_eng(w), headers=bearer("mgr-a")).json()
    for method, url, kw in (("get", _eng(w), {}), ("patch", _eng(w), {"json": {"name": "x"}}),
                            ("post", _eng(w) + "/close", {"json": {"reason": "x"}}),
                            ("get", f"/clients/{w['client']['A']}/engagements", {})):
        r = getattr(api, method)(url, headers=bearer("mgr-b"), **kw)
        assert _err(r) == (404, "not_found"), (method, url)
    assert api.get(_eng(w), headers=bearer("mgr-a")).json() == before
    # Cùng mã E1 ở khách hàng B là engagement khác, của chính mgr-b
    assert api.get(_eng(w, key="B"), headers=bearer("mgr-b")).json()["client_id"] == w["client"]["B"]


def test_close_blocks_new_batches_and_documents(api, world):
    w = world
    assert api.post(_eng(w) + "/close", headers=bearer("mgr-a"), json={}).status_code == 422  # bắt buộc lý do
    assert _err(api.post(_eng(w) + "/close", headers=bearer("rev-a"), json={"reason": "x"})) == (403, "forbidden")
    r = api.post(_eng(w) + "/close", headers=bearer("mgr-a"), json={"reason": "Hoàn tất kỳ quyết toán"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["closed_by"], body["close_reason"]) == ("closed", "mgr-a", "Hoàn tất kỳ quyết toán")
    assert body["closed_at"] and body["updated_by"] == "mgr-a"
    closed = _audit(w["client"]["A"], "engagement_closed")[-1]
    assert (closed.actor, closed.after_data["from"], closed.after_data["to"]) == ("mgr-a", "active", "closed")

    # Không nhận lô mới, không nhận chứng từ mới vào lô cũ
    new_batch = api.post("/batches", headers=bearer("req-a"), json={"client_id": w["client"]["A"], "engagement_id": "E1"})
    assert _err(new_batch) == (409, "engagement_closed")
    up = upload(api, "req-a", w["batch_a1"], "kiem_tra_2.xml", NEUTRAL_XML)
    assert _err(up) == (409, "engagement_closed") and up.headers.get("X-Correlation-ID")
    # Không sửa / đóng lại engagement đã đóng
    assert _err(api.patch(_eng(w), headers=bearer("mgr-a"), json={"name": "x"})) == (409, "engagement_closed")
    assert _err(api.post(_eng(w) + "/close", headers=bearer("mgr-a"), json={"reason": "x"})) == (409, "engagement_closed")
    # Hồ sơ đã có vẫn đọc được; quyền duyệt của EM giữ nguyên
    assert api.get(f"/documents/{w['doc_req_a']}", headers=bearer("mgr-a")).status_code == 200
    assert api.get(f"/batches/{w['batch_a1']}/approval-summary", headers=bearer("mgr-a")).status_code == 200
    # Engagement khác của cùng khách hàng không bị ảnh hưởng
    other = api.post("/batches", headers=bearer("req-a-e2"), json={"client_id": w["client"]["A"], "engagement_id": "E2"})
    assert other.status_code == 201
    assert upload(api, "req-a-e2", other.json()["id"], INVOICE_1, invoice(INVOICE_1)).status_code in (200, 201)
    # Danh sách và /clients hiện trạng thái đóng cho frontend
    listed = {e["engagement_id"]: e["status"] for e in
              api.get(f"/clients/{w['client']['A']}/engagements", headers=bearer(ADMIN)).json()}
    assert listed == {"E1": "closed", "E2": "active"}
    assert [e["engagement_id"] for e in api.get(f"/clients/{w['client']['A']}/engagements",
                                                params={"status": "active"}, headers=bearer(ADMIN)).json()] == ["E2"]
    mine = api.get("/clients", headers=bearer("req-a")).json()
    [e1] = [e for c in mine for e in c["engagements"] if e["engagement_id"] == "E1"]
    assert e1["status"] == "closed"


def test_list_shows_only_engagements_with_a_role(api, world):
    w = world
    a = w["client"]["A"]
    assert [e["engagement_id"] for e in api.get(f"/clients/{a}/engagements", headers=bearer("mgr-a")).json()] == ["E1"]
    assert [e["engagement_id"] for e in api.get(f"/clients/{a}/engagements", headers=bearer(ADMIN)).json()] == ["E1", "E2"]
