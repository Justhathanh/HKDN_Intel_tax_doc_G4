"""Real browser / backend / worker; Google Sheets provider is explicitly mock-only."""
import os
import time
import uuid

import pytest
from tests.test_e2e_frontend_playwright import (FIXTURES_DIR, PW_PASSWORD, _api_login, _launch_browser,
                                                _observe, _ui_login, live_stack, playwright_sync)


@pytest.mark.skipif(os.getenv("GOOGLE_SHEETS_MOCK") != "1" or os.getenv("E2E_API_URL"),
                    reason="Requires isolated local stack and explicit Google mock mode")
def test_web_export_create_append_and_download(live_stack):
    api = live_stack["api_url"]
    with playwright_sync.sync_playwright() as p:
        ctx = p.request.new_context(base_url=api)
        def headers(role):
            return {"Authorization": "Bearer " + _api_login(api, live_stack[role + "_user"], PW_PASSWORD)}
        requester, reviewer, manager = (headers(role) for role in ("requester", "reviewer", "manager"))
        scope = ctx.get("/me", headers=requester).json()["engagements"][0]
        batch = ctx.post("/batches", headers=requester, data={"client_id": scope["client_id"], "engagement_id": scope["engagement_id"]})
        assert batch.status == 201, batch.text()
        batch_id = batch.json()["id"]
        file = FIXTURES_DIR / "xml" / "tct_hdon_01_vat10_standard.xml"
        upload = ctx.post(f"/batches/{batch_id}/documents", headers={**requester, "Idempotency-Key": str(uuid.uuid4())},
                          multipart={"file": {"name": file.name, "mimeType": "application/xml", "buffer": file.read_bytes()}})
        assert upload.status == 201, upload.text()
        doc = upload.json()["document_id"]
        for _ in range(80):
            latest = ctx.get(f"/documents/{doc}/jobs", headers=requester).json().get("latest") or {}
            if latest.get("status") == "succeeded": break
            time.sleep(0.25)
        else: pytest.fail(f"Worker did not complete: {latest}")
        triage = ctx.post(f"/batches/{batch_id}/documents/{doc}/triage", headers=requester, data={"decision": "ACCEPT"})
        assert triage.status == 200, triage.text()
        submit = ctx.post(f"/documents/{doc}/submit-review", headers=reviewer, data={"outcome": "WAITING_MANAGER_APPROVAL", "note": "Test approval"})
        assert submit.status == 200, submit.text()
        approve = ctx.post(f"/batches/{batch_id}/approve", headers=manager, data={"document_ids": [doc]})
        assert approve.status == 200, approve.text()
        browser = _launch_browser(p)
        page = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1", accept_downloads=True)
        try:
            _ui_login(page, live_stack["frontend_url"], live_stack["requester_user"], PW_PASSWORD)
            page.get_by_role("navigation").get_by_role("link", name="Xuất dữ liệu", exact=True).click()
            batch_select = page.locator(".manager-approval-filters select").nth(0)
            batch_select.locator(f'option[value="{batch_id}"]').wait_for(state="attached", timeout=15000)
            batch_select.select_option(batch_id)
            fmt = page.get_by_label("Định dạng")
            def create():
                with page.expect_response(lambda r: r.url.endswith("/exports") and r.request.method == "POST") as response:
                    page.get_by_role("button", name="Tạo Export Job").click()
                    page.locator(".confirmation-dialog button").last.click()
                assert response.value.status == 201, response.value.text()
                job = response.value.json()
                assert job["status"] == "completed", job
                assert job["document_ids"] == [doc]
                return job
            fmt.select_option("google_sheets")
            created = create()
            assert created["mode"] == "mock" and created["target_url"] is None
            assert not created["reconciliation"]["mismatch"]
            page.get_by_text("Mô phỏng", exact=True).wait_for(timeout=10000)
            _observe(page, "Requester - mock Google Sheet created, no live link")
            target = created["spreadsheet_id"]
            selector = page.locator(".manager-approval-filters select").nth(2)
            selector.locator(f'option[value="{target}"]').wait_for(state="attached", timeout=10000)
            selector.select_option(target)
            appended = create()
            assert appended["spreadsheet_id"] == target and appended["reconciliation"]["already_present"] == [doc]
            assert not appended["reconciliation"]["mismatch"]
            _observe(page, "Requester - append same ID without duplicates")
            for format in ("csv", "json"):
                fmt.select_option(format)
                job = create()
                row = page.get_by_role("row").filter(has_text=job["id"])
                with page.expect_download() as downloaded:
                    row.get_by_role("button", name="Tải xuống").click()
                assert downloaded.value.suggested_filename.endswith("." + format)
            _observe(page, "Requester - CSV and JSON downloads")
        finally:
            browser.close()
            ctx.dispose()
