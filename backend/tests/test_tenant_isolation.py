"""Cách ly dữ liệu giữa khách hàng ở mọi API, dùng token thật và quyền trong database (G4T-94, RFP SEC 01).

- Âm: engagement_manager của khách hàng B dùng ID của khách hàng A ở mọi API có ID → 404 `not_found`, nội dung
  giống hệt ID không tồn tại, không chứa ID nào của A.
- Dương: engagement_manager của A dùng ID của A → không bị chặn.
- Phủ route: mọi API phải được xếp vào một nhóm bên dưới; API mới chưa xếp thì test này đỏ.
Phân quyền theo role trong cùng khách hàng nằm ở tests/test_role_permissions.py.
"""
import uuid

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import main
from app.db import SessionLocal
from app.worker import process_one
from tests.authz_world import NEUTRAL_XML, bearer, build_world, clean_copy, upload

# Mọi API có ID trong URL: cách gọi, theo ID của dữ liệu khách hàng `t`.
ID_ROUTES = {
    ("POST", "/clients/{client_id}/entities"): lambda t: ("post", f"/clients/{t['client']}/entities",
                                                       {"json": {"tax_id": "0108877665-001", "legal_name": "Chi nhanh"}}),
    ("POST", "/batches/{batch_id}/documents"): lambda t: ("post", f"/batches/{t['batch']}/documents",
                                                       {"files": {"file": ("kiem_tra.xml", NEUTRAL_XML)},
                                                        "headers": {"Idempotency-Key": str(uuid.uuid4())}}),
    ("POST", "/batches/{batch_id}/documents/submit"): lambda t: (
        "post", f"/batches/{t['batch']}/documents/submit",
        {"json": {"document_ids": [t["document"]], "reason": "Gửi hàng loạt"}}),
    ("GET", "/batches/{batch_id}/manifest"): lambda t: ("get", f"/batches/{t['batch']}/manifest", {}),
    ("DELETE", "/submissions/{submission_id}"): lambda t: ("delete", f"/submissions/{t['document']}", {}),
    ("GET", "/documents/{document_id}"): lambda t: ("get", f"/documents/{t['document']}", {}),
    ("GET", "/documents/{document_id}/status"): lambda t: ("get", f"/documents/{t['document']}/status", {}),
    ("GET", "/documents/{document_id}/extraction"): lambda t: ("get", f"/documents/{t['document']}/extraction", {}),
    ("GET", "/documents/{document_id}/original"): lambda t: ("get", f"/documents/{t['document']}/original", {}),
    ("GET", "/documents/{document_id}/integrity"): lambda t: ("get", f"/documents/{t['document']}/integrity", {}),
    ("GET", "/documents/{document_id}/jobs"): lambda t: ("get", f"/documents/{t['document']}/jobs", {}),
    ("GET", "/jobs/{job_id}"): lambda t: ("get", f"/jobs/{t['job']}", {}),
    ("POST", "/jobs/{job_id}/retry"): lambda t: ("post", f"/jobs/{t['retry_job']}/retry", {}),
    # G4T-98: triage, queue và màn hình Reviewer
    ("POST", "/batches/{batch_id}/documents/{document_id}/triage/restore"): lambda t: (
        "post", f"/batches/{t['batch']}/documents/{t['document']}/triage/restore", {}),    ("POST", "/batches/{batch_id}/documents/{document_id}/triage"): lambda t: (
        "post", f"/batches/{t['batch']}/documents/{t['document']}/triage", {"json": {"decision": "ACCEPT"}}),
    ("GET", "/batches/{batch_id}/review-status"): lambda t: ("get", f"/batches/{t['batch']}/review-status", {}),
    ("GET", "/clients/{client_id}/engagements/{engagement_id}/review-status"): lambda t: (
        "get", f"/clients/{t['client']}/engagements/E1/review-status", {}),
    ("GET", "/review-queues/{queue}"): lambda t: ("get", "/review-queues/READY_FOR_REVIEW",
                                                  {"params": {"batch_id": t["batch"]}}),
    ("GET", "/documents/{document_id}/review"): lambda t: ("get", f"/documents/{t['document']}/review", {}),
    ("GET", "/documents/{document_id}/original"): lambda t: ("get", f"/documents/{t['document']}/original", {}),
    ("PATCH", "/documents/{document_id}/fields/{field_id}"): lambda t: (
        "patch", f"/documents/{t['document']}/fields/{t['job']}", {"json": {"value": "1", "reason": "x"}}),
    ("POST", "/documents/{document_id}/submit-review"): lambda t: (
        "post", f"/documents/{t['document']}/submit-review", {"json": {"outcome": "WAITING_MANAGER_APPROVAL"}}),
    ("POST", "/documents/{document_id}/ready-for-review"): lambda t: (
        "post", f"/documents/{t['document']}/ready-for-review", {"json": {"reason": "Đã đối chiếu bản gốc"}}),
    # G4T-33: Manager duyệt / trả hồ sơ
    ("GET", "/batches/{batch_id}/approval-summary"): lambda t: ("get", f"/batches/{t['batch']}/approval-summary", {}),
    ("GET", "/batches/{batch_id}/approvals"): lambda t: ("get", f"/batches/{t['batch']}/approvals", {}),
    ("POST", "/batches/{batch_id}/approve"): lambda t: ("post", f"/batches/{t['batch']}/approve", {"json": {}}),
    ("POST", "/batches/{batch_id}/return"): lambda t: (
        "post", f"/batches/{t['batch']}/return",
        {"json": {"document_ids": [t["document"]], "to": "reviewer", "reason": "x"}}),
    # G4T-60: xem và tải export
    ("GET", "/exports/{export_id}"): lambda t: ("get", f"/exports/{t['export']}", {}),
    ("GET", "/exports/{export_id}/download"): lambda t: ("get", f"/exports/{t['export']}/download", {}),
    ("POST", "/documents/{document_id}/reprocess"): lambda t: ("post", f"/documents/{t['document']}/reprocess", {}),
    # G4T-105: EM Reject, Requester xem kết quả và gửi lại
    ("POST", "/batches/{batch_id}/reject"): lambda t: (
        "post", f"/batches/{t['batch']}/reject", {"json": {"document_ids": [t["document"]], "reason": "x"}}),
    ("GET", "/documents/{document_id}/decision"): lambda t: ("get", f"/documents/{t['document']}/decision", {}),
    ("POST", "/documents/{document_id}/resubmit"): lambda t: (
        "post", f"/documents/{t['document']}/resubmit", {"json": {"note": "Da bo sung"}}),
    # G4T-106: vòng đời engagement
    ("GET", "/clients/{client_id}/engagements"): lambda t: ("get", f"/clients/{t['client']}/engagements", {}),
    ("POST", "/clients/{client_id}/engagements"): lambda t: (
        "post", f"/clients/{t['client']}/engagements", {"json": {"code": "E9", "name": "Quyet toan 2026"}}),
    ("GET", "/clients/{client_id}/engagements/{engagement_id}"): lambda t: (
        "get", f"/clients/{t['client']}/engagements/E1", {}),
    ("PATCH", "/clients/{client_id}/engagements/{engagement_id}"): lambda t: (
        "patch", f"/clients/{t['client']}/engagements/E1", {"json": {"name": "Ho so thue 2026"}}),
    ("POST", "/clients/{client_id}/engagements/{engagement_id}/close"): lambda t: (
        "post", f"/clients/{t['client']}/engagements/E1/close", {"json": {"reason": "Hoan tat ky quyet toan"}}),
}
# API mà engagement_manager không phải role thực hiện (Reviewer sửa / gửi), hoặc cần dữ liệu chuẩn bị trước:
# vẫn test cách ly khách hàng ở trên, còn đường thành công nằm ở file test riêng.
OWN_PATH_TESTED_ELSEWHERE = {
    ("POST", "/clients/{client_id}/entities"): "chỉ administrator; test ở test_tax_entities.py",
    ("PATCH", "/documents/{document_id}/fields/{field_id}"): "role reviewer; test ở test_review_workflow.py",
    ("POST", "/documents/{document_id}/submit-review"): "role reviewer; test ở test_review_workflow.py",
    ("POST", "/documents/{document_id}/ready-for-review"): "role reviewer; test ở test_review_workflow.py",
    ("POST", "/documents/{document_id}/reprocess"): "chỉ Manager; kiểm thử nghiệp vụ riêng",
    ("DELETE", "/submissions/{submission_id}"): "chỉ xóa upload technical reject của chính người gửi; test riêng",
    ("POST", "/batches/{batch_id}/approve"): "cần hồ sơ đã review; test ở test_approval.py",
    ("POST", "/batches/{batch_id}/return"): "cần hồ sơ đã review; test ở test_approval.py",
    ("POST", "/batches/{batch_id}/reject"): "cần hồ sơ đã review; test ở test_reject_resubmit.py",
    ("POST", "/documents/{document_id}/resubmit"): "role requester, hồ sơ bị trả; test ở test_reject_resubmit.py",
}
# API nhận client_id + engagement_id trong body.
BODY_CLIENT_ROUTES = {
    ("POST", "/batches"): lambda t: ("post", "/batches", {"json": {"client_id": t["client"], "engagement_id": "E1"}}),
    ("POST", "/exports"): lambda t: ("post", "/exports", {"json": {"batch_id": t["batch"]}}),  # G4T-60
}
# API quản trị hệ thống: chỉ administrator, người khác 403 (test ở test_role_permissions.py).
ADMIN_ROUTES = {
    # G4T-108: tested in test_admin_dashboard.py and test_system_settings.py
    ("GET", "/admin/dashboard"),
    # G4T-115: Admin-only operational endpoints.
    ("GET", "/admin/audit-logs"),
    ("GET", "/admin/system-health"),
    ("GET", "/admin/settings"),
    ("GET", "/admin/settings/audit"),
    ("PATCH", "/admin/settings/{key}"),
    ("POST", "/clients"), ("POST", "/admin/engagements"), ("GET", "/admin/engagement-roles"),
    ("POST", "/admin/engagement-roles"), ("PATCH", "/admin/engagement-roles/{grant_id}"),
    ("DELETE", "/admin/engagement-roles/{grant_id}"),
    # G4T-107: quản lý tài khoản và nhật ký quản trị hệ thống
    ("GET", "/admin/users"),
    ("POST", "/admin/users"),
    ("PATCH", "/admin/users/{user_id}"),
    ("PATCH", "/admin/users/{user_id}/status"),
    ("DELETE", "/admin/users/{user_id}"),
    ("GET", "/admin/system-audit"),
    ("GET", "/admin/notifications"),
    ("GET", "/admin/notifications/count"),
    ("POST", "/admin/notifications/read-all"),
    ("POST", "/tax-intelligence/rule-versions"),
    ("DELETE", "/trash/submissions/{submission_id}/permanent"),
    ("POST", "/trash/users/{user_id}/restore"),
    ("DELETE", "/trash/users/{user_id}/permanent"),
}
# API không trả dữ liệu của một khách hàng cụ thể, hoặc tự lọc theo quyền. Lý do ghi bên cạnh.
NO_TENANT_ROUTES = {
    ("GET", "/google-sheets/connection"): "Self-only OAuth grant, requires export permission; test_google_oauth.py",
    ("POST", "/google-sheets/connect"): "OAuth state bound to authenticated exporter; test_google_oauth.py",
    ("POST", "/google-sheets/callback"): "OAuth code/state bound to authenticated exporter; test_google_oauth.py",
    ("DELETE", "/google-sheets/connection"): "Unlinks only the current user's grant, including revoked exporters; test_google_oauth.py",
    ("GET", "/health"): "không có dữ liệu",
    ("GET", "/retry-policy"): "cấu hình chung",
    ("GET", "/auth/config"): "cấu hình đăng nhập OIDC công khai",
    ("POST", "/auth/login"): "đăng nhập qua OIDC",
    ("POST", "/auth/dev-token"): "đăng nhập môi trường dev (tắt thì 404)",
    ("GET", "/me"): "chỉ trả quyền của chính người gọi",
    ("POST", "/ai/chat"): "tự tìm trong phạm vi dữ liệu của người gọi; test ở test_ai_assistant.py",
    ("GET", "/documents"): "tự lọc theo quyền trước phân trang; test ở test_security_sprint4.py",
    ("GET", "/clients"): "tự lọc theo quyền; test ở test_role_permissions.py",
    ("GET", "/submissions"): "tự lọc theo quyền qua visible_documents_condition",
    ("GET", "/workflow-history"): "engagement and actor scoped; tested in test_role_permissions.py",
    ("GET", "/exports"): "tự giới hạn theo engagement và người tạo Export Job",
    ("GET", "/jobs/dead-letter"): "tự lọc theo quyền; test riêng bên dưới",
    ("GET", "/approvals/pending"): "chỉ engagement người gọi có quyền duyệt; test ở test_reject_resubmit.py",
    ("GET", "/admin/notifications"): "chỉ thông báo của admin đang đăng nhập; test ở test_password_reset.py",
    ("GET", "/admin/notifications/count"): "chỉ số thông báo của admin đang đăng nhập; test ở test_password_reset.py",
    ("POST", "/auth/password-reset/requests"): "yêu cầu chỉ nhắm tới tài khoản được nhập; test ở test_password_reset.py",
    ("POST", "/auth/password-reset/confirm"): "token đặt lại mật khẩu dùng một lần; test ở test_password_reset.py",
    ("POST", "/auth/password/change"): "chỉ đổi mật khẩu của principal hiện tại; test ở test_password_reset.py",
    ("GET", "/tax-intelligence/scopes"): "chỉ trả batch trong các engagement hiện được cấp cho user",
    ("GET", "/tax-intelligence/rule-versions"): "các phiên bản quy tắc dùng chung; quyền quản trị ghi được kiểm tra riêng",
    ("GET", "/tax-intelligence/reconciliations"): "chỉ trả báo cáo trong phạm vi engagement hiện được cấp cho user",
    ("GET", "/trash"): "admin xem tất cả; user chỉ xem upload họ xóa trong engagement còn quyền",
}
# Route có ID cần được phân quyền riêng; test nghiệp vụ tương ứng xác minh cách ly và quyền truy cập.
SCOPED_ROUTES_TESTED_ELSEWHERE = {
    ("GET", "/tax-intelligence/reconciliations/{report_id}"),
    ("GET", "/tax-intelligence/reconciliations/{report_id}/evidence"),
    ("POST", "/tax-intelligence/reconciliations"),
    ("POST", "/trash/submissions/{submission_id}/restore"),
}
NOT_FOUND_BODY = {"error_code": "not_found", "message": "Không tìm thấy dữ liệu hoặc bạn không có quyền truy cập.",
                  "submission_id": None, "document_id": None}


@pytest.fixture()
def world(api):
    w = build_world(api)
    a = {"client": w["client"]["A"], "batch": w["batch_a1"], "document": w["doc_req_a"], "job": w["job_req_a"],
         "retry_job": w["job_dlq"]}
    # G4T-60: một export thật của khách hàng A, từ một hóa đơn sạch khác để doc_req_a vẫn ở bước review
    r = upload(api, "req-a2", w["batch_a1"], "hd_0000046.xml", clean_copy("0000046"))
    assert r.status_code == 201, r.text
    ok2 = r.json()["document_id"]
    while process_one(SessionLocal, main.store, worker_id="w-isolation"):
        pass
    assert api.post(f"/batches/{w['batch_a1']}/documents/{ok2}/triage", json={"decision": "ACCEPT"},
                    headers=bearer("req-a2")).status_code == 200
    assert api.post(f"/documents/{ok2}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                    headers=bearer("rev-a")).status_code == 200
    assert api.post(f"/batches/{w['batch_a1']}/approve", json={"document_ids": [ok2]},
                    headers=bearer("mgr-a")).status_code == 200
    r = api.post("/exports", json={"batch_id": w["batch_a1"], "document_ids": [ok2]}, headers=bearer("mgr-a"))
    assert r.status_code == 201, r.text
    a["export"] = r.json()["id"]
    return w, a


def _call(api, head: dict, spec):
    method, path, kw = spec
    kw = dict(kw)
    kw["headers"] = {**head, **kw.get("headers", {})}
    return getattr(api, method)(path, **kw)


def _app_routes() -> set[tuple[str, str]]:
    all_routes = list(main.app.routes) + list(main.access_router.routes)
    return {(m, r.path) for r in all_routes if isinstance(r, APIRoute) for m in r.methods}


def test_every_route_is_classified():
    """API mới phải được xếp vào một nhóm ở trên (và có test phân quyền) trước khi merge."""
    classified = (set(ID_ROUTES) | set(BODY_CLIENT_ROUTES) | ADMIN_ROUTES |
                  set(NO_TENANT_ROUTES) | SCOPED_ROUTES_TESTED_ELSEWHERE)
    missing = _app_routes() - classified
    assert not missing, f"API chưa có kiểm tra phân quyền: {sorted(missing)}"
    extra = classified - _app_routes()
    assert not extra, f"Bảng có API không còn tồn tại: {sorted(extra)}"
    assert all("{" not in path for _, path in NO_TENANT_ROUTES), "API có ID không được để ở nhóm không gắn khách hàng"


@pytest.mark.parametrize("route", sorted(ID_ROUTES) + sorted(BODY_CLIENT_ROUTES))
def test_other_tenant_ids_are_hidden(api, world, route):
    w, a = world
    r = _call(api, bearer("mgr-b"), {**ID_ROUTES, **BODY_CLIENT_ROUTES}[route](a))
    assert (r.status_code, r.json()) == (404, NOT_FOUND_BODY), (route, r.text)
    for value in a.values():
        assert value not in r.text


@pytest.mark.parametrize("route", sorted(ID_ROUTES))
def test_other_tenant_looks_like_missing(api, world, route):
    """Không phân biệt được 'của khách hàng khác' với 'không tồn tại'."""
    _, a = world
    fake = {k: str(uuid.uuid4()) for k in a}
    cross = _call(api, bearer("mgr-b"), ID_ROUTES[route](a))
    missing = _call(api, bearer("mgr-b"), ID_ROUTES[route](fake))
    assert (cross.status_code, cross.json()) == (missing.status_code, missing.json())


@pytest.mark.parametrize("route", sorted(set(ID_ROUTES) - set(OWN_PATH_TESTED_ELSEWHERE))
                         + sorted(set(BODY_CLIENT_ROUTES) - {("POST", "/batches")}))
def test_own_ids_are_allowed(api, world, route):
    _, a = world
    # Upload and triage belong to Requester; Manager is intentionally read/approve/export only.
    user = "req-a" if route in {("POST", "/batches/{batch_id}/documents"),
                                ("POST", "/batches/{batch_id}/documents/submit"),
                                ("POST", "/batches/{batch_id}/documents/{document_id}/triage"),
        ("POST", "/batches/{batch_id}/documents/{document_id}/triage/restore")} else "mgr-a"
    if route == ("POST", "/batches/{batch_id}/documents/{document_id}/triage/restore"):
        payload = f"<restore>{uuid.uuid4()}</restore>".encode("utf-8")
        created = upload(
            api, user, a["batch"],
            f"restore-{uuid.uuid4()}.xml", payload
        )
        assert created.status_code in (200, 201), created.text
        document_id = created.json()["document_id"]

        triaged = api.post(
            f"/batches/{a['batch']}/documents/{document_id}/triage",
            json={"decision": "DUPLICATE", "reason": "Test restore"},
            headers=bearer(user),
        )
        assert triaged.status_code == 200, triaged.text

        r = api.post(
            f"/batches/{a['batch']}/documents/{document_id}/triage/restore",
            headers=bearer(user),
        )
    else:
        r = _call(api, bearer(user), {**ID_ROUTES, **BODY_CLIENT_ROUTES}[route](a))

    assert r.status_code in (200, 201), (route, r.status_code, r.text)


@pytest.mark.parametrize("route", sorted(ID_ROUTES) + sorted(BODY_CLIENT_ROUTES))
def test_user_without_any_role_sees_nothing(api, world, route):
    _, a = world
    r = _call(api, bearer("user-no-role"), {**ID_ROUTES, **BODY_CLIENT_ROUTES}[route](a))
    assert (r.status_code, r.json()) == (404, NOT_FOUND_BODY)


@pytest.mark.parametrize("route", sorted(set(ID_ROUTES) | set(BODY_CLIENT_ROUTES) | ADMIN_ROUTES
                                         | {("GET", "/jobs/dead-letter"), ("GET", "/me"), ("GET", "/clients"), ("GET", "/submissions"), ("GET", "/documents"), ("GET", "/exports")}))
def test_requires_login(api, world, route):
    _, a = world
    method, path = route
    url = path.replace("{grant_id}", "1").replace("{key}", "max_attempts")
    for key, value in (("{client_id}", a["client"]), ("{batch_id}", a["batch"]),
                       ("{document_id}", a["document"]), ("{job_id}", a["job"]), ("{engagement_id}", "E1"),
                       ("{queue}", "READY_FOR_REVIEW"), ("{submission_id}", a["document"]), ("{field_id}", a["job"]),
                       ("{export_id}", a.get("export", a["job"]))):
        url = url.replace(key, value)
    r = api.request(method, url)
    assert (r.status_code, r.json()["error_code"]) == (401, "unauthenticated")


def test_legacy_headers_no_longer_authenticate(api, world):
    """Header tự khai X-User / X-Client-Ids không còn có tác dụng (lỗ hổng đã ghi ở PR #28)."""
    _, a = world
    raw = TestClient(main.app)  # gửi header nguyên văn, không qua lớp chuyển đổi của test cũ
    head = {"X-User": "mgr-a", "X-Client-Ids": a["client"]}
    assert raw.get(f"/documents/{a['document']}", headers=head).status_code == 401
    forged = {**bearer("mgr-b"), "X-User": "mgr-a", "X-Client-Ids": a["client"]}
    assert raw.get(f"/documents/{a['document']}", headers=forged).status_code == 404


def test_dead_letter_list_is_scoped(api, world):
    w, _ = world
    own = api.get("/jobs/dead-letter", headers=bearer("mgr-a")).json()
    assert w["job_dlq"] in {i["job_id"] for i in own["items"]}
    assert api.get("/jobs/dead-letter", headers=bearer("admin-1")).json()["total"] >= own["total"]
    for user in ("mgr-b", "user-no-role"):
        assert api.get("/jobs/dead-letter", headers=bearer(user)).json() == {"total": 0, "items": []}
    assert api.get("/jobs/dead-letter", headers=bearer("admin-1")).json()["total"] >= 1


def test_manifest_only_lists_own_batch(api, world):
    w, _ = world
    items = api.get(f"/batches/{w['batch_b1']}/manifest", headers=bearer("mgr-b")).json()["items"]
    assert {i["document_id"] for i in items} == {w["doc_b"]}
