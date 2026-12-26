"""G4T-57: kiểm tra phân loại trên web với môi trường local của G4T-92."""
import json
import os

import pytest

from tests.test_e2e_frontend_playwright import FIXTURES_DIR, _ui_login, live_stack, playwright_sync


def test_g4t57_classification_web(live_stack):
    """Đối chiếu nhãn thật trên web với Ground Truth, chỉ dùng môi trường tạm."""
    if not live_stack["reviewer_user"]:
        pytest.skip("Chỉ dùng dữ liệu seed local")
    truth = json.loads((FIXTURES_DIR / "ground_truth.json").read_text(encoding="utf-8"))["files"]
    names = ["invoice_digital_text_layer.pdf", "tax_notice_cqt.pdf", "tax_payment_receipt_nsnn.pdf",
             "non_tax_contract.pdf", "mixed_documents_multi_page.pdf"]
    with playwright_sync.sync_playwright() as p:
        headed = os.getenv("THTAX_SHOW_WEB") == "1"
        options = {"headless": not headed, "slow_mo": 300 if headed else 0}
        if headed:
            options["args"] = ["--start-maximized"]
        try:
            browser = p.chromium.launch(**options)
        except playwright_sync.Error:
            browser = p.chromium.launch(channel="msedge", **options)
        try:
            page = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
            _ui_login(page, live_stack["frontend_url"], live_stack["requester_user"], live_stack["requester_pass"])
            nav = page.get_by_role("navigation")
            nav.get_by_role("link", name="Tiếp nhận chứng từ").click()
            for index in (0, 1):
                select = page.locator("select").nth(index)
                select.locator("option").nth(1).wait_for(state="attached")
                select.select_option(index=1)
            page.locator('input[type="file"]').set_input_files(
                [str(FIXTURES_DIR / truth[name]["relative_path"]) for name in names])
            page.get_by_role("button", name="Tạo batch và gửi chứng từ").click()
            dialog = page.get_by_role("dialog")
            dialog.get_by_role("button", name=names[-1]).wait_for()
            dialog.get_by_role("button", name="Đóng", exact=True).click()
            nav.get_by_role("link", name="Lịch sử xử lý").click()
            failures = []
            for name in names:
                row = page.get_by_role("row").filter(has_text=name)
                for attempt in range(10):
                    try:
                        row.get_by_text("Thành công").wait_for(timeout=2000)
                        break
                    except playwright_sync.TimeoutError:
                        if attempt == 9:
                            raise
                        page.get_by_role("button", name="Làm mới", exact=True).click()
                row.get_by_role("button", name="Xem", exact=True).click()
                panel = page.get_by_role("region", name="Kết quả phân loại chứng từ")
                panel.scroll_into_view_if_needed()
                expected = truth[name]["expected_document_type"]
                actual = panel.inner_text().split("\n", 1)[-1].strip()
                print(f"\n{name} | expected {expected} | {actual}", flush=True)
                if not panel.get_by_text(expected, exact=True).count():
                    failures.append(name)
                if os.getenv("THTAX_SHOW_WEB") == "1" and os.getenv("THTAX_PAUSE_57") == "1":
                    input(f"[{names.index(name) + 1}/{len(names)}] {name} - Nhấn Enter trong Terminal để tiếp tục... ")
                elif headed:
                    page.wait_for_timeout(4000)
                page.get_by_role("button", name="Đóng", exact=True).click()
                panel.wait_for(state="hidden")
            assert not failures, f"Missing or wrong classification: {failures}"
        finally:
            browser.close()
