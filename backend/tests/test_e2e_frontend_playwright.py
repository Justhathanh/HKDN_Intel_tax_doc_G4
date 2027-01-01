"""Kiểm thử End-to-End trình duyệt thật với Playwright (Frontend + Backend + Worker thật, không mock) — G4T-92 & Sprint 4.

Có thể chạy theo 2 chế độ:
1. Chế độ Docker Compose / Live Server:
   Đặt `E2E_FRONTEND_URL=http://localhost:5173`, `E2E_API_URL=http://localhost:8000`,
   và tùy chọn `E2E_USERNAME`, `E2E_PASSWORD`.
2. Chế độ tự khởi chạy cục bộ (mặc định):
   Tự bật backend `uvicorn` (kèm DB tạm riêng + tài khoản demo), worker thật, và frontend Vite thật trên cổng trống.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

BACKEND_DIR = Path(__file__).resolve().parents[1]
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

PW_REQUESTER_USER = "demo.pw.requester"
PW_REVIEWER_USER = "demo.pw.reviewer"
PW_MANAGER_USER = "demo.pw.manager"
PW_ADMIN_USER = "demo.pw.admin"
PW_PASSWORD = "PlaywrightPass#2026"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_http(url: str, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status < 500:
                    return
        except Exception:
            time.sleep(0.3)
    raise TimeoutError(f"Service did not become ready at {url} within {timeout}s")


def _launch_browser(p):
    """Dùng Chromium nếu có sẵn, fallback sang Microsoft Edge trên Windows để không cần tải binary lớn."""
    headed = os.getenv("THTAX_SHOW_WEB") == "1"
    options = {"headless": not headed, "slow_mo": 300 if headed else 0}
    if headed:
        options["args"] = ["--start-maximized"]
    try:
        return p.chromium.launch(**options)
    except Exception:
        return p.chromium.launch(channel="msedge", **options)


def _observe(page, step):
    if os.getenv("THTAX_SHOW_WEB") == "1":
        print(f"\n[Web] {step}", flush=True)
        page.wait_for_timeout(4000)


def _api_login(api_url: str, username: str, password: str) -> str:
    payload = json.dumps({"username": username, "password": password}).encode("utf-8")
    req = urllib.request.Request(
        f"{api_url}/auth/login",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))["access_token"]


def _ui_login(page, fe_url: str, username: str, password: str) -> None:
    page.goto(fe_url, wait_until="networkidle")
    page.get_by_placeholder("Nhập tên đăng nhập").fill(username)
    page.get_by_placeholder("Nhập mật khẩu").fill(password)
    with page.expect_response(lambda r: r.url.endswith("/auth/login")) as login_response:
        page.get_by_role("button", name="Đăng nhập").click()
    response = login_response.value
    assert response.status == 200, response.text() if response.status != 200 else ""
    try:
        page.locator(".shell").wait_for(timeout=15000)
    except Exception:
        print("Login UI:", page.url, page.locator("body").inner_text()[:600], flush=True)
        raise
    nav = page.locator("#workspace-navigation nav")
    if not nav.is_visible():
        page.locator(".ux-menu-toggle").click()
    nav.get_by_role("link", name="Dashboard", exact=True).wait_for(timeout=15000)


@pytest.fixture(scope="module")
def live_stack():
    env_fe = os.getenv("E2E_FRONTEND_URL")
    env_api = os.getenv("E2E_API_URL")
    if env_fe and env_api:
        yield {
            "frontend_url": env_fe.rstrip("/"),
            "api_url": env_api.rstrip("/"),
            "requester_user": os.getenv("E2E_USERNAME", "demo.requester1"),
            "requester_pass": os.getenv("E2E_PASSWORD", PW_PASSWORD),
            "reviewer_user": None,
            "manager_user": None,
            "admin_user": None,
        }
        return

    npm_bin = shutil.which("npm")
    if not npm_bin or not (FRONTEND_DIR / "node_modules").exists():
        pytest.skip("Cần Node/npm và frontend/node_modules để chạy Playwright local")

    tmp_dir = Path(tempfile.mkdtemp(prefix="thtax_e2e_"))
    db_url = f"sqlite:///{tmp_dir / 'e2e.db'}"
    originals_dir = tmp_dir / "originals"
    originals_dir.mkdir(parents=True, exist_ok=True)

    api_port = _free_port()
    fe_port = _free_port()
    api_url = f"http://127.0.0.1:{api_port}"
    fe_url = f"http://127.0.0.1:{fe_port}"

    be_env = {
        **os.environ,
        "DATABASE_URL": db_url,
        "ORIGINALS_DIR": str(originals_dir),
        "CORS_ORIGINS": fe_url,
        "AUTH_JWKS_URL": "",
        "AUTH_JWT_SECRET": "playwright-e2e-local-jwt-signing-secret-2026-0001",
        "AUTH_DEV_LOGIN": "0",
    }

    seed_script = (
        "from app.db import Base, SessionLocal, engine; "
        "from app import domain_models, models; "
        "from app.passwords import hash_password; "
        "Base.metadata.create_all(engine); "
        "db = SessionLocal(); "
        "c = models.Client(name='Cty Playwright E2E', tax_id='0108877665'); "
        "db.add(c); db.flush(); "
        "db.add(domain_models.TaxEntity(client_id=c.id, legal_name='Cty Playwright E2E', tax_id='0108877665', is_active=True)); "
        "db.add(models.Engagement(client_id=c.id, code='ENG-PW-01')); "
        f"pw = hash_password('{PW_PASSWORD}'); "
        f"db.add(models.UserAccount(user_id='{PW_REQUESTER_USER}')); "
        f"db.add(models.UserAccount(user_id='{PW_REVIEWER_USER}')); "
        f"db.add(models.UserAccount(user_id='{PW_MANAGER_USER}')); "
        f"db.add(models.UserAccount(user_id='{PW_ADMIN_USER}')); "
        f"db.add(models.UserEngagementRole(user_id='{PW_REQUESTER_USER}', client_id=c.id, engagement_id='ENG-PW-01', role='requester', granted_by='e2e-seed')); "
        f"db.add(models.UserCredential(user_id='{PW_REQUESTER_USER}', password_hash=pw, is_active=True)); "
        f"db.add(models.UserEngagementRole(user_id='{PW_REVIEWER_USER}', client_id=c.id, engagement_id='ENG-PW-01', role='reviewer', granted_by='e2e-seed')); "
        f"db.add(models.UserCredential(user_id='{PW_REVIEWER_USER}', password_hash=pw, is_active=True)); "
        f"db.add(models.UserEngagementRole(user_id='{PW_MANAGER_USER}', client_id=c.id, engagement_id='ENG-PW-01', role='engagement_manager', granted_by='e2e-seed')); "
        f"db.add(models.UserCredential(user_id='{PW_MANAGER_USER}', password_hash=pw, is_active=True)); "
        f"db.add(models.UserSystemRole(user_id='{PW_ADMIN_USER}', role='administrator', granted_by='e2e-seed')); "
        f"db.add(models.UserCredential(user_id='{PW_ADMIN_USER}', password_hash=pw, is_active=True)); "
        "db.commit(); db.close()"
    )
    subprocess.run(
        [sys.executable, "-c", seed_script],
        cwd=str(BACKEND_DIR),
        env=be_env,
        check=True,
    )

    api_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(api_port)],
        cwd=str(BACKEND_DIR),
        env=be_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    worker_proc = subprocess.Popen(
        [sys.executable, "-m", "app.worker"],
        cwd=str(BACKEND_DIR),
        env={**be_env, "ORIGINALS_BACKEND": "local", "QUEUE_POLL_INTERVAL": "0.3"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    fe_env = {**os.environ, "VITE_API": api_url}
    fe_proc = subprocess.Popen(
        [shutil.which("node") or "node", str(FRONTEND_DIR / "node_modules/vite/bin/vite.js"), "--host", "127.0.0.1", "--port", str(fe_port)],
        cwd=str(FRONTEND_DIR),
        env=fe_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        _wait_http(f"{api_url}/openapi.json")
        _wait_http(fe_url)
        yield {
            "frontend_url": fe_url,
            "api_url": api_url,
            "requester_user": PW_REQUESTER_USER,
            "requester_pass": PW_PASSWORD,
            "reviewer_user": PW_REVIEWER_USER,
            "manager_user": PW_MANAGER_USER,
            "admin_user": PW_ADMIN_USER,
        }
    finally:
        for process in (fe_proc, worker_proc, api_proc):
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


def test_playwright_e2e_upload_and_real_backend_processing(live_stack):
    """Kiểm chứng đăng nhập mật khẩu thật -> Tiếp nhận chứng từ (XML + PDF) -> Worker thật xử lý -> Lịch sử xử lý."""
    fe_url = live_stack["frontend_url"]
    api_url = live_stack["api_url"]
    username = live_stack["requester_user"]
    password = live_stack["requester_pass"]
    xml_file = FIXTURES_DIR / "xml" / "tct_hdon_01_vat10_standard.xml"
    pdf_file = FIXTURES_DIR / "pdf" / "invoice_digital_text_layer.pdf"

    with playwright_sync.sync_playwright() as p:
        browser = _launch_browser(p)
        page = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            # 1. Đăng nhập qua form tài khoản + mật khẩu thật
            _ui_login(page, fe_url, username, password)
            page.get_by_text("Đã xác thực").wait_for(timeout=10000)

            # 2. Mở trang Tiếp nhận chứng từ và chọn Khách hàng + Engagement được cấp quyền
            page.get_by_role("navigation").get_by_role("link", name="Tiếp nhận chứng từ").click()
            page.get_by_role("heading", name="Tiếp nhận chứng từ").wait_for(timeout=10000)

            selects = page.locator("select")
            client_select = selects.nth(0)
            client_select.locator("option").nth(1).wait_for(state="attached", timeout=10000)
            first_client_value = client_select.locator("option").nth(1).get_attribute("value")
            client_select.select_option(first_client_value)

            eng_select = selects.nth(1)
            eng_select.locator("option").nth(1).wait_for(state="attached", timeout=10000)
            first_eng_value = eng_select.locator("option").nth(1).get_attribute("value")
            eng_select.select_option(first_eng_value)

            # 3. Chọn 2 file thật (XML + PDF text-layer) và bấm Tạo batch và gửi chứng từ
            page.locator('input[type="file"]').set_input_files([str(xml_file), str(pdf_file)])
            page.get_by_text("tct_hdon_01_vat10_standard.xml").wait_for(timeout=5000)
            page.get_by_text("invoice_digital_text_layer.pdf").wait_for(timeout=5000)

            with page.expect_response(lambda r: r.url.endswith("/batches") and r.request.method == "POST") as b_resp:
                page.get_by_role("button", name="Tạo batch và gửi chứng từ").click()
                page.locator(".confirmation-dialog button").last.click()
            assert b_resp.value.status == 201
            batch_id = b_resp.value.json()["id"]
            assert batch_id

            page.get_by_text("Batch hiện tại:").wait_for(timeout=15000)

            dialog = page.get_by_role("dialog")
            dialog.get_by_role("button", name=xml_file.name).click()
            # Chờ Worker hoàn tất extraction; Requester không được quyết định trước bước này.
            xml_row = dialog.locator(".g97-file-row").filter(has_text=xml_file.name)
            xml_checkbox = xml_row.locator(".g97-file-checkbox input")
            playwright_sync.expect(xml_checkbox).to_be_enabled(timeout=20000)
            playwright_sync.expect(dialog.get_by_text("Tên người mua", exact=True).first).to_be_visible(timeout=10000)
            xml_checkbox.check()
            dialog.get_by_role("combobox").select_option("ACCEPT")
            dialog.get_by_role("button", name="Chuyển sang Reviewer · Sẵn sàng xem xét").click()
            page.locator(".confirmation-dialog button").last.click()
            dialog.get_by_text("Đã lưu quyết định cho 1/1 chứng từ được chọn.").wait_for(timeout=10000)
            _observe(page, "Requester - upload and inspection")
            dialog.get_by_role("button", name="Đóng", exact=True).click()
            dialog.wait_for(state="hidden")

            # 4. Xác nhận Worker thật hoàn tất cả 2 job qua API xác thực JWT
            token = _api_login(api_url, username, password)
            auth_headers = {"Authorization": f"Bearer {token}"}

            manifest_req = urllib.request.Request(f"{api_url}/batches/{batch_id}/manifest", headers=auth_headers)
            with urllib.request.urlopen(manifest_req, timeout=5) as resp:
                manifest = json.loads(resp.read().decode("utf-8"))

            doc_ids = [item["document_id"] for item in manifest["items"] if item.get("document_id")]
            assert len(doc_ids) == 2

            deadline = time.monotonic() + 15.0
            for doc_id in doc_ids:
                while True:
                    jobs_req = urllib.request.Request(f"{api_url}/documents/{doc_id}/jobs", headers=auth_headers)
                    with urllib.request.urlopen(jobs_req, timeout=5) as resp:
                        jobs_data = json.loads(resp.read().decode("utf-8"))
                    latest = jobs_data.get("latest")
                    if latest and latest["status"] == "succeeded":
                        break
                    if time.monotonic() > deadline:
                        raise AssertionError(f"Worker did not finish job for {doc_id}: {latest}")
                    time.sleep(0.4)

            # 5. Chuyển sang trang Lịch sử xử lý trên giao diện thật và kiểm tra trạng thái "Thành công"
            page.get_by_role("navigation").get_by_role("link", name="Lịch sử xử lý").click()
            page.get_by_role("heading", name="Lịch sử xử lý").wait_for(timeout=10000)
            page.get_by_role("cell", name="tct_hdon_01_vat10_standard.xml").wait_for(timeout=10000)
            page.get_by_role("cell", name="invoice_digital_text_layer.pdf").wait_for(timeout=10000)
            assert page.get_by_text("Hoàn tất", exact=True).count() >= 2
            _observe(page, "Requester - processing history")
            if live_stack["reviewer_user"]:
                _review_and_export(browser, live_stack, batch_id, doc_ids, xml_file)
        finally:
            browser.close()


def _review_and_export(browser, stack, batch_id, doc_ids, xml_file):
    """Chỉ chạy với tài khoản seed cục bộ. Manager qua UI và export qua API thật."""
    api_url = stack["api_url"]
    reviewer = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
    try:
        _ui_login(reviewer, stack["frontend_url"], stack["reviewer_user"], PW_PASSWORD)
        reviewer.get_by_role("navigation").get_by_role("link", name="Kiểm duyệt & OCR").click(timeout=10000)

        def submit(corrected, returned=False):
            row = reviewer.get_by_role("row").filter(has_text=xml_file.name)
            reviewer.bring_to_front()
            row.get_by_role("button", name="Kiểm duyệt").click(timeout=10000)
            field = reviewer.locator(".review-field").filter(
                has=reviewer.get_by_role("heading", name="Tên người mua", exact=True))

            field.locator("input").fill(corrected, timeout=10000)
            field.locator("textarea").fill("Đối chiếu với hóa đơn gốc")
            field.get_by_role("button", name="Lưu nháp").click()
            reviewer.locator(".confirmation-dialog button").last.click()
            reviewer.get_by_text("Đã lưu chỉnh sửa và cập nhật validation.").wait_for(timeout=10000)
            if returned:
                reviewer.get_by_role("button", name="Đóng", exact=True).click()
                row.get_by_role("checkbox").check()
                with reviewer.expect_response(lambda r: r.url.endswith("/ready-for-review") and r.request.method == "POST") as ready:
                    reviewer.locator(".review-ready-action button").click()
                    reviewer.locator(".confirmation-dialog button").last.click()
                assert ready.value.status == 200, ready.value.text()
                reviewer.get_by_role("button", name="Sẵn sàng xem xét", exact=True).click()
                row.get_by_role("button", name="Kiểm duyệt").click(timeout=10000)
            reviewer.get_by_label("Ghi chú / Lý do xử lý").fill("Đủ điều kiện trình duyệt")
            _observe(reviewer, "Reviewer - submit review")
            reviewer.once("dialog", lambda dialog: dialog.accept())
            with reviewer.expect_response(lambda r: r.url.endswith("/submit-review") and r.request.method == "POST") as req:
                reviewer.get_by_role("button", name="Xác nhận và gửi Manager").click(timeout=10000)
                reviewer.locator(".confirmation-dialog button").last.click()
            assert req.value.status == 200
            state = req.value.json()
            doc = state["document_id"]
            assert doc in doc_ids and state["review_status"] == "WAITING_MANAGER_APPROVAL"
            return doc

        wait_filter = reviewer.get_by_label("Thời gian chờ (trong hàng đợi)")
        with reviewer.expect_response(lambda r: "/review-queues/" in r.url and "min_wait_hours=24" in r.url) as waiting:
            wait_filter.select_option("24")
        assert waiting.value.status == 200 and waiting.value.json()["total"] == 0
        reviewer.get_by_role("button", name="Bỏ lọc").click()
        requester_filter = reviewer.get_by_label("Người gửi (Requester)")
        requester_filter.locator(f'option[value="{stack["requester_user"]}"]').wait_for(state="attached", timeout=10000)
        with reviewer.expect_response(lambda r: "/review-queues/" in r.url and "requester=" in r.url) as filtered:
            requester_filter.select_option(stack["requester_user"])
        assert filtered.value.status == 200
        assert all(stack["requester_user"] in item["submitted_by"] for item in filtered.value.json()["items"])
        reviewer.get_by_role("button", name="Bỏ lọc").click()
        doc = submit("Công ty QA lần đầu")

        def auth(role):
            token = _api_login(api_url, stack[role + "_user"], PW_PASSWORD)
            return {"Authorization": f"Bearer {token}"}

        client = reviewer.request
        requester = auth("requester")
        payload = {"batch_id": batch_id, "document_ids": [doc], "format": "json"}
        denied = client.post(f"{api_url}/exports", data=payload, headers=requester)
        assert denied.status == 409 and denied.json()["error_code"] == "export_not_allowed"
        manager = auth("manager")
        manager_return = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            _ui_login(manager_return, stack["frontend_url"], stack["manager_user"], PW_PASSWORD)
            manager_return.get_by_role("navigation").get_by_role("link", name="Phê duyệt chứng từ").click()
            batch_select = manager_return.locator(".manager-approval-filters select").nth(2)
            batch_select.locator(f'option[value="{batch_id}"]').wait_for(state="attached", timeout=15000)
            batch_select.select_option(batch_id)
            manager_return.get_by_role("row").filter(has_text=xml_file.name).get_by_role("checkbox").check()
            manager_return.get_by_label("Chuyển về").select_option("reviewer")
            manager_return.get_by_label("Lý do trả hoặc từ chối", exact=False).fill("Kiểm tra tên bên mua")
            _observe(manager_return, "Manager - return with reason")
            with manager_return.expect_response(lambda r: r.url.endswith(f"/batches/{batch_id}/return") and r.request.method == "POST") as returned:
                manager_return.get_by_role("button", name="Trả 1 chứng từ về Reviewer").click()
                manager_return.locator(".confirmation-dialog button").last.click()
            assert returned.value.status == 200 and returned.value.json()["returned_to"] == "reviewer"
        finally:
            manager_return.close()
        assert client.post(f"{api_url}/exports", data=payload, headers=requester).status == 409
        reviewer.get_by_role("button", name="Cần chỉnh sửa").click(timeout=10000)
        reviewer.get_by_role("row").filter(has_text=xml_file.name).wait_for(timeout=10000)
        _observe(reviewer, "Reviewer - returned by Manager via API, export blocked")
        corrected = "Công ty QA đã đối chiếu"
        assert submit(corrected, returned=True) == doc
        manager_page = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            _ui_login(manager_page, stack["frontend_url"], stack["manager_user"], PW_PASSWORD)
            manager_page.get_by_role("navigation").get_by_role("link", name="Phê duyệt chứng từ").click()
            batch_select = manager_page.locator(".manager-approval-filters select").nth(2)
            batch_select.locator(f'option[value="{batch_id}"]').wait_for(state="attached", timeout=15000)
            batch_select.select_option(batch_id)
            row = manager_page.get_by_role("row").filter(has_text=xml_file.name)
            row.get_by_role("button", name="Xem bằng chứng").click(timeout=10000)
            evidence_row = manager_page.get_by_role("row").filter(has_text="Tên người mua")
            playwright_sync.expect(evidence_row.first).to_contain_text(corrected, timeout=10000)
            _observe(manager_page, "Manager - Vietnamese field labels and original values")
            manager_page.get_by_role("button", name="Đóng", exact=True).click()
            row.get_by_role("checkbox").check()
            with manager_page.expect_response(lambda r: r.url.endswith(f"/batches/{batch_id}/approve") and r.request.method == "POST") as approved:
                manager_page.get_by_role("button", name="Phê duyệt 1 chứng từ đủ điều kiện").click()
                manager_page.locator(".confirmation-dialog button").last.click()
            assert approved.value.status == 200, approved.value.text()
        finally:
            manager_page.close()
        result = client.post(f"{api_url}/exports", data=payload, headers=requester)
        assert result.status == 201, result.text()
        download = f"{api_url}/exports/{result.json()['id']}/download"
        assert client.get(download, headers=auth("admin")).status == 200
        response = client.get(download, headers=requester)
        assert response.status == 200
        data = response.json()
        assert data["manifest"]["document_ids"] == [doc]
        record, = data["documents"]
        assert record["fields"]["buyer_name"] == corrected
        assert record["approval_status"] == "APPROVED"
        print("[API] Manager approved, Admin and Requester export download 200")
    finally:
        reviewer.close()


def test_playwright_e2e_reviewer_role_hides_upload_menu(live_stack):
    """Kiểm chứng giao diện phân quyền thật: role reviewer không thấy menu Tiếp nhận chứng từ."""
    reviewer_user = live_stack["reviewer_user"]
    if not reviewer_user:
        pytest.skip("Chỉ chạy tự động với tài khoản reviewer seed cục bộ")

    fe_url = live_stack["frontend_url"]
    with playwright_sync.sync_playwright() as p:
        browser = _launch_browser(p)
        page = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            _ui_login(page, fe_url, reviewer_user, PW_PASSWORD)
            _observe(page, "Reviewer - dashboard")
            assert page.get_by_role("link", name="Tiếp nhận chứng từ").count() == 0
        finally:
            browser.close()


def test_playwright_e2e_manager_and_admin_roles(live_stack):
    """Kiểm chứng giao diện thật cho 2 role còn lại: engagement_manager và administrator."""
    manager_user = live_stack["manager_user"]
    admin_user = live_stack["admin_user"]
    if not manager_user or not admin_user:
        pytest.skip("Chỉ chạy tự động với tài khoản manager/admin seed cục bộ")

    fe_url = live_stack["frontend_url"]
    with playwright_sync.sync_playwright() as p:
        browser = _launch_browser(p)

        # 1. Manager chỉ quản lý, duyệt và xuất; Requester tiếp nhận chứng từ.
        page_mgr = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            _ui_login(page_mgr, fe_url, manager_user, PW_PASSWORD)
            _observe(page_mgr, "Manager - dashboard")
            nav_mgr = page_mgr.get_by_role("navigation")
            assert nav_mgr.get_by_role("link", name="Tiếp nhận chứng từ").count() == 0
            assert nav_mgr.get_by_role("link", name="Engagement").count() == 1
            approval_link = nav_mgr.get_by_role("link", name="Phê duyệt chứng từ")
            assert approval_link.count() == 1
            approval_link.click()
            page_mgr.get_by_role("heading", name="Phê duyệt chứng từ").wait_for(timeout=10000)
        finally:
            page_mgr.close()

        # 2. Administrator has global business permissions (Sprint 6 decision).
        page_adm = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            _ui_login(page_adm, fe_url, admin_user, PW_PASSWORD)
            # Admin has a different dashboard; navigation proves login.
            # Admin has a different dashboard; navigation proves login.
            _observe(page_adm, "Admin - dashboard")
            nav_adm = page_adm.get_by_role("navigation")
            assert nav_adm.get_by_role("link", name="Khách hàng").count() == 1
            assert nav_adm.get_by_role("link", name="Phân quyền").count() == 1
            assert nav_adm.get_by_role("link", name="Tiếp nhận chứng từ").count() == 1
            assert nav_adm.get_by_role("link", name="Danh sách chứng từ").count() == 1
        finally:
            page_adm.close()
            browser.close()


def test_playwright_admin_create_and_unlock_temporary_account(live_stack):
    """Real UI: create scoped account, force password change, lock and unlock."""
    if not live_stack["admin_user"]:
        pytest.skip("Isolated local stack required")
    fe_url = live_stack["frontend_url"]
    temporary = "Temp-Account-Test-2027!"
    permanent = "New-Account-Test-2027!"
    uid = "pw-temp-reviewer"
    with playwright_sync.sync_playwright() as p:
        browser = _launch_browser(p)
        admin = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        member = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            admin.bring_to_front()
            _ui_login(admin, fe_url, live_stack["admin_user"], PW_PASSWORD)
            admin.get_by_role("link", name="Tài khoản & phân quyền").click()
            admin.get_by_role("heading", name="Tạo tài khoản").wait_for(timeout=15000)
            form = admin.locator("form.g107-form").first
            form.locator("input").nth(0).fill(uid.upper())
            form.locator("input").nth(1).fill("Playwright Temp Reviewer")
            form.locator("input[type=email]").fill("pw-reviewer@example.invalid")
            form.locator("input[type=password]").fill(temporary)
            form.locator("select").nth(0).select_option(label="Cty Playwright E2E")
            form.locator("select").nth(1).select_option("ENG-PW-01")
            form.locator("select").nth(2).select_option("reviewer")
            form.get_by_role("button", name="Tạo tài khoản").click()
            admin.locator(".confirmation-dialog").get_by_role("button", name="Tạo tài khoản").click()
            row = admin.locator(f'[data-account-id="{uid}"]')
            row.wait_for(timeout=15000)
            _observe(admin, "Admin - created reviewer with temporary password")
            member.bring_to_front()
            member.goto(fe_url, wait_until="networkidle")
            member.get_by_placeholder("Nhập tên đăng nhập").fill(uid)
            member.get_by_placeholder("Nhập mật khẩu").fill(temporary)
            member.get_by_role("button", name="Đăng nhập").click()
            member.get_by_role("heading", name="Đổi mật khẩu tạm thời").wait_for(timeout=15000)
            assert member.get_by_role("navigation").count() == 0
            _observe(member, "Reviewer - first login must change password")
            member.get_by_placeholder("Nhập mật khẩu mới (ít nhất 12 ký tự)").fill(permanent)
            member.get_by_placeholder("Nhập lại mật khẩu mới").fill(permanent)
            member.get_by_role("button", name="Đổi mật khẩu").click()
            member.locator(".confirmation-dialog").get_by_role("button", name="Đổi mật khẩu").click()
            member.get_by_role("heading", name="Không gian làm việc").wait_for(timeout=15000)
            assert member.get_by_role("link", name="Tiếp nhận chứng từ").count() == 0
            _observe(member, "Reviewer - workspace after password change")
            row.get_by_role("button", name="Chi tiết").click()
            modal = admin.locator(".g107-detail-modal")
            modal.get_by_role("button", name="Khóa tài khoản", exact=True).click()
            admin.locator(".confirmation-dialog").get_by_role("button", name="Khóa tài khoản").click()
            modal.get_by_role("button", name="Mở khóa tài khoản", exact=True).wait_for(timeout=15000)
            _observe(admin, "Admin - locked account")
            modal.get_by_role("button", name="Mở khóa tài khoản", exact=True).click()
            admin.locator(".confirmation-dialog").get_by_role("button", name="Mở khóa").click()
            modal.get_by_role("button", name="Khóa tài khoản", exact=True).wait_for(timeout=15000)
            _observe(admin, "Admin - unlocked account")
        finally:
            browser.close()
