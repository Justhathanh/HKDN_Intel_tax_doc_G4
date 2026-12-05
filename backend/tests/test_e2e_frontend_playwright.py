"""Kiểm thử End-to-End trình duyệt thật với Playwright (Frontend + Backend + Worker thật, không mock) — G4T-92.

Có thể chạy theo 2 chế độ:
1. Chế độ Docker Compose / Live Server:
   Đặt `E2E_FRONTEND_URL=http://localhost:5173` và `E2E_API_URL=http://localhost:8000`.
2. Chế độ tự khởi chạy cục bộ (mặc định):
   Tự bật backend `uvicorn` (kèm DB tạm riêng), worker thật, và frontend Vite thật trên cổng trống.
"""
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
    try:
        return p.chromium.launch(headless=True)
    except Exception:
        return p.chromium.launch(channel="msedge", headless=True)


@pytest.fixture(scope="module")
def live_stack():
    env_fe = os.getenv("E2E_FRONTEND_URL")
    env_api = os.getenv("E2E_API_URL")
    if env_fe and env_api:
        yield {"frontend_url": env_fe.rstrip("/"), "api_url": env_api.rstrip("/")}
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
    }

    # Tạo bảng DB trước khi khởi động API & Worker
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from app.db import Base, engine; from app import domain_models, models; Base.metadata.create_all(engine)",
        ],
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
        yield {"frontend_url": fe_url, "api_url": api_url}
    finally:
        stop_worker.set()
        fe_proc.terminate()
        api_proc.terminate()
        fe_proc.wait(timeout=5)
        api_proc.wait(timeout=5)


def test_playwright_e2e_upload_and_real_backend_processing(live_stack):
    """Kiểm chứng giao diện FE thật tạo batch, upload XML + PDF, hiển thị kết quả và Worker xử lý thật."""
    fe_url = live_stack["frontend_url"]
    api_url = live_stack["api_url"]
    xml_file = FIXTURES_DIR / "xml" / "tct_hdon_01_vat10_standard.xml"
    pdf_file = FIXTURES_DIR / "pdf" / "invoice_digital_text_layer.pdf"

    with playwright_sync.sync_playwright() as p:
        browser = _launch_browser(p)
        page = browser.new_page()
        try:
            page.goto(fe_url, wait_until="networkidle")

            # 1. Tạo client & lô hồ sơ trên giao diện thật và lấy client_id từ phản hồi API thật
            page.get_by_placeholder("Nhập tên khách hàng").fill("Cty Playwright E2E")
            page.get_by_placeholder("Nhập mã số thuế").fill("0108877665")
            page.get_by_placeholder("Nhập mã hợp đồng").fill("ENG-PW-01")
            with page.expect_response(lambda r: r.url.endswith("/clients") and r.request.method == "POST") as c_resp:
                page.get_by_role("button", name="Tạo lô hồ sơ").click()
            client_id = c_resp.value.json()["id"]

            page.get_by_text("Tạo lô hồ sơ thành công!").wait_for(timeout=10000)
            batch_line = page.locator("text=/Mã lô:/").inner_text()
            batch_id = batch_line.split("Mã lô:")[-1].strip()
            assert batch_id

            # 2. Chọn 2 file thật (XML + PDF text-layer) và bấm Tải tài liệu lên
            page.locator('input[type="file"]').set_input_files([str(xml_file), str(pdf_file)])
            page.get_by_text("File đã chọn (2)").wait_for(timeout=5000)
            page.get_by_role("button", name="Tải tài liệu lên").click()

            page.get_by_text("Đã gửi thành công 2 tài liệu.").wait_for(timeout=15000)

            # 3. Xác nhận bảng danh sách tài liệu trên FE hiển thị đúng dữ liệu thật từ BE
            page.get_by_role("cell", name="tct_hdon_01_vat10_standard.xml").wait_for(timeout=10000)
            page.get_by_role("cell", name="invoice_digital_text_layer.pdf").wait_for(timeout=10000)
            assert page.get_by_role("cell", name="Đã nhận").count() >= 2

            # 4. Mở panel "Chi tiết tài liệu" trên FE
            page.get_by_role("button", name="Xem chi tiết").first.click()
            page.get_by_role("heading", name="Chi tiết tài liệu").wait_for(timeout=5000)
            page.get_by_text("Trạng thái tài liệu: Đã nhận").wait_for(timeout=5000)

            # 5. Xác nhận Worker thật đã xử lý xong các job tương ứng qua API Backend thật
            import json
            manifest_req = urllib.request.Request(
                f"{api_url}/batches/{batch_id}/manifest",
                headers={"X-User": "nhanvien.dev", "X-Client-Ids": client_id},
            )
            with urllib.request.urlopen(manifest_req, timeout=5) as resp:
                manifest = json.loads(resp.read().decode("utf-8"))

            doc_ids = [item["document_id"] for item in manifest["items"] if item.get("document_id")]
            assert len(doc_ids) == 2

            # Đợi tối đa 15s để Worker thật hoàn tất cả 2 job
            deadline = time.monotonic() + 15.0
            for doc_id in doc_ids:
                while True:
                    jobs_req = urllib.request.Request(
                        f"{api_url}/documents/{doc_id}/jobs",
                        headers={"X-User": "nhanvien.dev", "X-Client-Ids": client_id},
                    )
                    with urllib.request.urlopen(jobs_req, timeout=5) as resp:
                        jobs_data = json.loads(resp.read().decode("utf-8"))
                    latest = jobs_data.get("latest")
                    if latest and latest["status"] == "succeeded":
                        break
                    if time.monotonic() > deadline:
                        raise AssertionError(f"Worker did not finish job for {doc_id}: {latest}")
                    time.sleep(0.4)
        finally:
            browser.close()
