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
import threading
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
    page.get_by_role("button", name="Đăng nhập").click()
    page.get_by_role("heading", name="Không gian làm việc").wait_for(timeout=15000)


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

    stop_worker = threading.Event()

    def _worker_loop():
        worker_code = (
            "import time; "
            "from app.db import SessionLocal; "
            "from app.storage import LocalWriteOnceStore; "
            "from app.worker import process_one; "
            "store = LocalWriteOnceStore(); "
            "[process_one(SessionLocal, store, 'pw-e2e-worker') or time.sleep(0.3) for _ in range(120)]"
        )
        subprocess.run(
            [sys.executable, "-c", worker_code],
            cwd=str(BACKEND_DIR),
            env=be_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    worker_thread = threading.Thread(target=_worker_loop, daemon=True)
    worker_thread.start()

    fe_env = {**os.environ, "VITE_API": api_url}
    fe_proc = subprocess.Popen(
        [npm_bin, "run", "dev", "--", "--host", "127.0.0.1", "--port", str(fe_port)],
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
        stop_worker.set()
        fe_proc.terminate()
        api_proc.terminate()
        fe_proc.wait(timeout=5)
        api_proc.wait(timeout=5)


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
            assert b_resp.value.status == 201
            batch_id = b_resp.value.json()["id"]
            assert batch_id

            page.get_by_text("Batch hiện tại:").wait_for(timeout=15000)

            dialog = page.get_by_role("dialog")
            dialog.get_by_role("button", name=xml_file.name).click()
            # Chờ Worker hoàn tất extraction; Requester không được quyết định trước bước này.
            page.wait_for_function(
                "() => { const input = document.querySelector('.g97-file-checkbox input'); return input && !input.disabled; }",
                timeout=20000,
            )
            dialog.locator(".g97-file-checkbox input").first.check()
            dialog.get_by_role("combobox").select_option("ACCEPT")
            dialog.get_by_role("button", name="Chuyển sang Reviewer · Sẵn sàng xem xét").click()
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
            assert page.get_by_text("Thành công").count() >= 2
            _observe(page, "Requester - processing history")
            if live_stack["reviewer_user"]:
                _review_and_export(browser, live_stack, batch_id, doc_ids, xml_file)
        finally:
            browser.close()


def _review_and_export(browser, stack, batch_id, doc_ids, xml_file):
    """Chỉ chạy với tài khoản seed cục bộ. Manager và Export dùng API thật."""
    api_url = stack["api_url"]
    reviewer = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
    try:
        _ui_login(reviewer, stack["frontend_url"], stack["reviewer_user"], PW_PASSWORD)
        reviewer.get_by_role("navigation").get_by_role("link", name="Kiểm duyệt & OCR").click(timeout=10000)

        def submit(corrected):
            row = reviewer.get_by_role("row").filter(has_text=xml_file.name)
            row.get_by_role("button", name="Kiểm duyệt").click(timeout=10000)
            field = reviewer.locator(".review-field").filter(
                has=reviewer.get_by_role("heading", name="buyer_name", exact=True))

            field.locator("input").fill(corrected, timeout=10000)
            field.locator("textarea").fill("Đối chiếu với hóa đơn gốc")
            field.get_by_role("button", name="Lưu nháp").click()
            reviewer.get_by_text("Đã lưu chỉnh sửa và cập nhật validation.").wait_for(timeout=10000)
            reviewer.get_by_label("Ghi chú / Lý do xử lý").fill("Đủ điều kiện trình duyệt")
            _observe(reviewer, "Reviewer - submit review")
            reviewer.once("dialog", lambda dialog: dialog.accept())
            with reviewer.expect_response(lambda r: r.url.endswith("/submit-review") and r.request.method == "POST") as req:
                reviewer.get_by_role("button", name="Submit Review").click(timeout=10000)
            assert req.value.status == 200
            state = req.value.json()
            doc = state["document_id"]
            assert doc in doc_ids and state["review_status"] == "WAITING_MANAGER_APPROVAL"
            return doc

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
        returned = client.post(f"{api_url}/batches/{batch_id}/return", headers=manager,
                               data={"document_ids": [doc], "to": "reviewer", "reason": "Kiểm tra tên bên mua"})
        assert returned.status == 200 and returned.json()["returned_to"] == "reviewer"
        assert client.post(f"{api_url}/exports", data=payload, headers=requester).status == 409
        reviewer.get_by_role("button", name="Cần chỉnh sửa").click(timeout=10000)
        reviewer.get_by_role("row").filter(has_text=xml_file.name).wait_for(timeout=10000)
        _observe(reviewer, "Reviewer - returned by Manager via API, export blocked")
        corrected = "Công ty QA đã đối chiếu"
        assert submit(corrected) == doc
        approved = client.post(f"{api_url}/batches/{batch_id}/approve",
                               data={"document_ids": [doc]}, headers=manager)
        assert approved.status == 200, approved.text()
        result = client.post(f"{api_url}/exports", data=payload, headers=requester)
        assert result.status == 201, result.text()
        download = f"{api_url}/exports/{result.json()['id']}/download"
        assert client.get(download, headers=auth("admin")).status == 404
        response = client.get(download, headers=requester)
        assert response.status == 200
        data = response.json()
        assert data["manifest"]["document_ids"] == [doc]
        record, = data["documents"]
        assert record["fields"]["buyer_name"] == corrected
        assert record["approval_status"] == "APPROVED"
        print("[API] Manager approved, Admin download 404, Requester export 200")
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
            page.get_by_text("Đã xác thực").wait_for(timeout=10000)
            page.get_by_text("Nhân viên kiểm duyệt").first.wait_for(timeout=10000)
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

        # 1. Role engagement_manager: thấy cả Tiếp nhận chứng từ, Lịch sử xử lý và Engagement
        page_mgr = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            _ui_login(page_mgr, fe_url, manager_user, PW_PASSWORD)
            page_mgr.get_by_text("Đã xác thực").wait_for(timeout=10000)
            page_mgr.get_by_text("Quản lý dịch vụ").first.wait_for(timeout=10000)
            _observe(page_mgr, "Manager - dashboard")
            nav_mgr = page_mgr.get_by_role("navigation")
            assert nav_mgr.get_by_role("link", name="Tiếp nhận chứng từ").count() == 1
            assert nav_mgr.get_by_role("link", name="Engagement").count() == 1
            approval_link = nav_mgr.get_by_role("link", name="Phê duyệt chứng từ")
            assert approval_link.count() == 1
            approval_link.click()
            page_mgr.get_by_role("heading", name="Phê duyệt chứng từ").wait_for(timeout=10000)
        finally:
            page_mgr.close()

        # 2. Role administrator: chỉ thấy quản trị, ẩn Tiếp nhận chứng từ và Danh sách chứng từ
        page_adm = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
        try:
            _ui_login(page_adm, fe_url, admin_user, PW_PASSWORD)
            page_adm.get_by_text("Đã xác thực").wait_for(timeout=10000)
            page_adm.get_by_text("Quản trị viên").first.wait_for(timeout=10000)
            _observe(page_adm, "Admin - dashboard")
            nav_adm = page_adm.get_by_role("navigation")
            assert nav_adm.get_by_role("link", name="Khách hàng").count() == 1
            assert nav_adm.get_by_role("link", name="Phân quyền").count() == 1
            assert nav_adm.get_by_role("link", name="Tiếp nhận chứng từ").count() == 0
            assert nav_adm.get_by_role("link", name="Danh sách chứng từ").count() == 0
        finally:
            page_adm.close()
            browser.close()
