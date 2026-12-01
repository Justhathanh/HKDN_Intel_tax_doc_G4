"""Cách ly dữ liệu giữa khách hàng ở mọi API (G4T-94, RFP SEC 01): chống đổi ID (IDOR).

Mỗi khách hàng có một lô, một hóa đơn XML chính thức (dataset G4T-42) và một job. Khách hàng A còn có một job
nằm trong dead letter, tạo từ file XML trống `<kiem-tra/>` (không phải dữ liệu hóa đơn).

- Âm: người dùng của B dùng ID của A ở mọi API có ID → 404 `not_found`, nội dung trả về giống hệt khi ID không
  tồn tại (không lộ dữ liệu có tồn tại hay không), và không chứa ID nào của A.
- Dương: người dùng của A dùng ID của chính mình → không bị chặn.
- Phủ route: mọi API có tham số ID trong URL, hoặc nhận `client_id` trong body, phải có trong bảng bên dưới.
  API mới mà chưa thêm vào bảng thì test này đỏ.
"""
import json
import uuid
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from app import main
from app.db import SessionLocal
from app.worker import process_one

FIXTURES = Path(__file__).parent / "fixtures"
GROUND_TRUTH = json.loads((FIXTURES / "ground_truth.json").read_text(encoding="utf-8"))["files"]
INVOICE_A = "tct_hdon_01_vat10_standard.xml"
INVOICE_B = "tct_hdon_02_vat8_multi_rate.xml"


def _tenant(api, user: str, invoice: str) -> dict:
    meta = GROUND_TRUTH[invoice]
    head = {"X-User": user}
    cid = api.post("/clients", json={"name": f"KH {user}", "tax_id": meta["client_tax_id"]}, headers=head).json()["id"]
    head["X-Client-Ids"] = cid
    bid = api.post("/batches", json={"client_id": cid, "engagement_id": "E1"}, headers=head).json()["id"]
    r = api.post(f"/batches/{bid}/documents", files={"file": (invoice, (FIXTURES / meta["relative_path"]).read_bytes())},
                 headers={**head, "Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 201, r.json()
    doc = r.json()["document_id"]
    job = api.get(f"/documents/{doc}/jobs", headers=head).json()["latest"]["job_id"]
    return {"head": head, "client": cid, "batch": bid, "document": doc, "job": job}


@pytest.fixture()
def tenants(api):
    a = _tenant(api, "user-a", INVOICE_A)
    b = _tenant(api, "user-b", INVOICE_B)
    # Job dead letter của A: XML không thuộc chuẩn hóa đơn nào → xml_unsupported_variant, không thử lại.
    r = api.post(f"/batches/{a['batch']}/documents", files={"file": ("kiem_tra.xml", b"<kiem-tra/>")},
                 headers={**a["head"], "Idempotency-Key": str(uuid.uuid4())})
    a["dlq_document"] = r.json()["document_id"]
    while process_one(SessionLocal, main.store, worker_id="w-tenant"):
        pass
    a["dlq_job"] = api.get(f"/documents/{a['dlq_document']}/jobs", headers=a["head"]).json()["latest"]["job_id"]
    return a, b


# Mọi API có ID trong URL: cách gọi, và ID nào trong dữ liệu của khách hàng được dùng.
ID_ROUTES = {
    ("POST", "/clients/{client_id}/entities"): lambda t: ("post", f"/clients/{t['client']}/entities",
                                                       {"json": {"tax_id": "0100000001-001", "legal_name": "Chi nhánh"}}),
    ("POST", "/batches/{batch_id}/documents"): lambda t: ("post", f"/batches/{t['batch']}/documents",
                                                       {"files": {"file": ("kiem_tra.xml", b"<kiem-tra/>")},
                                                        "headers": {"Idempotency-Key": str(uuid.uuid4())}}),
    ("GET", "/batches/{batch_id}/manifest"): lambda t: ("get", f"/batches/{t['batch']}/manifest", {}),
    ("GET", "/documents/{document_id}"): lambda t: ("get", f"/documents/{t['document']}", {}),
    ("GET", "/documents/{document_id}/jobs"): lambda t: ("get", f"/documents/{t['document']}/jobs", {}),
    ("GET", "/jobs/{job_id}"): lambda t: ("get", f"/jobs/{t['job']}", {}),
    ("POST", "/jobs/{job_id}/retry"): lambda t: ("post", f"/jobs/{t.get('dlq_job', t['job'])}/retry", {}),
}
# API nhận client_id trong body.
BODY_CLIENT_ROUTES = {
    ("POST", "/batches"): lambda t: ("post", "/batches", {"json": {"client_id": t["client"], "engagement_id": "E2"}}),
}
# API không gắn với dữ liệu của một khách hàng nào. Lý do ghi bên cạnh.
NO_TENANT_ROUTES = {
    ("GET", "/health"): "không có dữ liệu",
    ("GET", "/retry-policy"): "cấu hình chung",
    ("POST", "/clients"): "tạo khách hàng mới; giới hạn role chờ bảng phân quyền (G4T-65)",
    ("GET", "/jobs/dead-letter"): "danh sách tự lọc theo phạm vi; test riêng bên dưới",
}


def _call(api, head: dict, spec):
    method, path, kw = spec
    kw = dict(kw)
    kw["headers"] = {**head, **kw.get("headers", {})}
    return getattr(api, method)(path, **kw)


def _app_routes() -> set[tuple[str, str]]:
    return {(m, r.path) for r in main.app.routes if isinstance(r, APIRoute) for m in r.methods}


def test_every_route_is_classified():
    """API mới phải được xếp vào một nhóm ở trên (và có test cách ly) trước khi merge."""
    classified = set(ID_ROUTES) | set(BODY_CLIENT_ROUTES) | set(NO_TENANT_ROUTES)
    missing = _app_routes() - classified
    assert not missing, f"API chưa có kiểm tra cách ly khách hàng: {sorted(missing)}"
    assert not (classified - _app_routes()), "Bảng có API không còn tồn tại"
    assert all("{" not in path for _, path in NO_TENANT_ROUTES), "API có ID không được để ở nhóm không gắn khách hàng"


@pytest.mark.parametrize("route", sorted(ID_ROUTES) + sorted(BODY_CLIENT_ROUTES))
def test_other_tenant_ids_are_hidden(api, tenants, route):
    a, b = tenants
    spec = {**ID_ROUTES, **BODY_CLIENT_ROUTES}[route](a)
    r = _call(api, b["head"], spec)
    assert r.status_code == 404, (route, r.status_code, r.text)
    assert r.json() == {"error_code": "not_found",
                        "message": "Không tìm thấy dữ liệu hoặc bạn không có quyền truy cập.",
                        "submission_id": None, "document_id": None}
    for value in (a["client"], a["batch"], a["document"], a["job"]):
        assert value not in r.text


@pytest.mark.parametrize("route", sorted(ID_ROUTES))
def test_other_tenant_looks_like_missing(api, tenants, route):
    """Không phân biệt được 'của khách hàng khác' với 'không tồn tại'."""
    a, b = tenants
    fake = {k: str(uuid.uuid4()) for k in ("client", "batch", "document", "job", "dlq_job")}
    cross = _call(api, b["head"], ID_ROUTES[route](a))
    missing = _call(api, b["head"], ID_ROUTES[route](fake))
    assert (cross.status_code, cross.json()) == (missing.status_code, missing.json())


@pytest.mark.parametrize("route", sorted(ID_ROUTES) + sorted(BODY_CLIENT_ROUTES))
def test_own_ids_are_allowed(api, tenants, route):
    a, _ = tenants
    r = _call(api, a["head"], {**ID_ROUTES, **BODY_CLIENT_ROUTES}[route](a))
    assert r.status_code in (200, 201), (route, r.status_code, r.text)


@pytest.mark.parametrize("route", sorted(ID_ROUTES) + sorted(BODY_CLIENT_ROUTES))
def test_no_client_scope_sees_nothing(api, tenants, route):
    """Đăng nhập nhưng không được cấp khách hàng nào: không thấy gì."""
    a, _ = tenants
    r = _call(api, {"X-User": "user-no-scope"}, {**ID_ROUTES, **BODY_CLIENT_ROUTES}[route](a))
    assert r.status_code == 404


@pytest.mark.parametrize("route", sorted(set(ID_ROUTES) | set(BODY_CLIENT_ROUTES) | {("GET", "/jobs/dead-letter")}))
def test_requires_login(api, tenants, route):
    a, _ = tenants
    spec = {**ID_ROUTES, **BODY_CLIENT_ROUTES}.get(route, lambda t: ("get", "/jobs/dead-letter", {}))(a)
    r = _call(api, {}, spec)
    assert (r.status_code, r.json()["error_code"]) == (401, "unauthenticated")


def test_dead_letter_list_is_scoped(api, tenants):
    a, b = tenants
    own = api.get("/jobs/dead-letter", headers=a["head"]).json()
    assert a["dlq_job"] in {i["job_id"] for i in own["items"]}
    other = api.get("/jobs/dead-letter", headers=b["head"]).json()
    assert other == {"total": 0, "items": []}
    assert api.get("/jobs/dead-letter", headers={"X-User": "user-no-scope"}).json() == {"total": 0, "items": []}


def test_manifest_only_lists_own_batch(api, tenants):
    a, b = tenants
    items = api.get(f"/batches/{b['batch']}/manifest", headers=b["head"]).json()["items"]
    assert {i["document_id"] for i in items} == {b["document"]}


@pytest.mark.xfail(strict=True, reason="Lỗ hổng đã biết: X-Client-Ids do người gọi tự khai. "
                                       "Sửa khi phạm vi lấy từ bảng gán quyền (PR #27, G4T-65).")
def test_self_declared_client_scope_is_not_trusted(api, tenants):
    a, b = tenants
    forged = {**b["head"], "X-Client-Ids": f"{b['client']},{a['client']}"}
    assert api.get(f"/documents/{a['document']}", headers=forged).status_code == 404
