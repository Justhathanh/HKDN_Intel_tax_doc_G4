"""Opt-in browser acceptance of the generated A/B/C datasets; no production database."""
import hashlib
import json
import os
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tests.test_e2e_frontend_playwright import (
    live_stack, playwright_sync, _launch_browser, _ui_login, _observe, _api_login, PW_PASSWORD,
)


@pytest.mark.skipif(not os.getenv("THTAX_ACCEPTANCE_ROOT"), reason="Set THTAX_ACCEPTANCE_ROOT to generated dataset parent")
def test_company_requester_scope_and_dataset_upload(live_stack):
    assert live_stack["admin_user"], "Run with the isolated local stack, not a live server."
    root = Path(os.environ["THTAX_ACCEPTANCE_ROOT"])
    samples = []
    for key in "abc":
        folder = root / f"thtax-company-{key}"
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["synthetic"] is True
        sample = next(row for row in manifest["samples"] if row["input_path"].lower().endswith(".xml"))
        file = (folder / sample["input_path"]).resolve()
        assert file.is_relative_to((folder / "inputs").resolve())
        assert hashlib.sha256(file.read_bytes()).hexdigest() == sample["sha256"]
        buyer = next(element for element in ET.parse(file).getroot().iter() if element.tag.split("}")[-1] == "NMua")
        mst = next(element.text for element in buyer if element.tag.split("}")[-1] == "MST")
        samples.append({"key": key, "file": file, "mst": mst})
    assert len({sample["mst"] for sample in samples}) == 3

    api = live_stack["api_url"]
    fe = live_stack["frontend_url"]
    with playwright_sync.sync_playwright() as p:
        browser = _launch_browser(p)
        ctl = p.request.new_context(base_url=api)
        try:
            admin = {"Authorization": f"Bearer {_api_login(api, live_stack['admin_user'], PW_PASSWORD)}"}
            for sample in samples:
                key, mst = sample["key"], sample["mst"]
                result = ctl.post("/clients", headers=admin, data={"name": f"Acceptance Company {key.upper()}", "tax_id": mst})
                assert result.status == 201, result.text()
                cid = result.json()["id"]
                eng = f"ACCEPTANCE-{key.upper()}"
                result = ctl.post("/admin/engagements", headers=admin, data={"client_id": cid, "code": eng})
                assert result.status == 201, result.text()
                uid = f"acceptance-requester-{key}"
                result = ctl.post("/admin/users", headers=admin, data={
                    "user_id": uid, "display_name": f"Requester {key.upper()}", "password": PW_PASSWORD,
                    "client_id": cid, "engagement_id": eng, "role": "requester",
                })
                assert result.status == 201, result.text()
                token = _api_login(api, uid, PW_PASSWORD)
                password = f"Changed-Acceptance-{key}-Password-2027!"
                changed = ctl.post("/auth/password/change", headers={"Authorization": f"Bearer {token}"}, data={"new_password": password})
                assert changed.status == 200, changed.text()
                sample.update(cid=cid, eng=eng, uid=uid, password=password, headers={"Authorization": f"Bearer {changed.json()['access_token']}"})

            for sample in samples:
                key, cid, eng, file, headers = (sample[k] for k in ("key", "cid", "eng", "file", "headers"))
                clients = ctl.get("/clients", headers=headers)
                assert clients.status == 200
                assert {c["id"] for c in clients.json()} == {cid}
                for other in samples:
                    if other is not sample:
                        denied = ctl.post("/batches", headers=headers, data={"client_id": other["cid"], "engagement_id": other["eng"]})
                        assert denied.status == 404, denied.text()
                page = browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB") == "1")
                try:
                    page.bring_to_front()
                    _ui_login(page, fe, sample["uid"], sample["password"])
                    page.get_by_role("navigation").get_by_role("link", name="Tiếp nhận chứng từ").click()
                    customer = page.locator("select").nth(0)
                    customer.locator("option").nth(1).wait_for(state="attached")
                    assert customer.locator("option").count() == 2
                    assert sample["mst"] in customer.locator("option").nth(1).inner_text()
                    assert customer.locator("option").nth(1).get_attribute("value") == cid
                    customer.select_option(cid)
                    engagement = page.locator("select").nth(1)
                    assert engagement.locator("option").count() == 2
                    engagement.select_option(eng)
                    page.locator('input[type="file"]').set_input_files(str(file))
                    with page.expect_response(lambda response: response.url.endswith("/batches") and response.request.method == "POST") as batch:
                        page.get_by_role("button", name="Tạo batch và gửi chứng từ").click()
                        page.locator(".confirmation-dialog button").last.click()
                    assert batch.value.status == 201
                    bid = batch.value.json()["id"]
                    sample["batch"] = bid
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        response = ctl.get(f"/batches/{bid}/manifest", headers=headers)
                        assert response.status == 200
                        rows = [item for item in response.json()["items"] if item.get("document_id")]
                        if rows:
                            doc = rows[0]["document_id"]
                            result = ctl.get(f"/documents/{doc}/jobs", headers=headers)
                            assert result.status == 200
                            latest = result.json().get("latest")
                            if latest and latest["status"] == "succeeded":
                                sample["doc"] = doc
                                break
                        time.sleep(0.4)
                    assert sample.get("doc"), f"Worker did not complete {key.upper()}"
                    _observe(page, f"Requester {key.upper()} - correct MST {sample['mst']}, upload processed")
                    print(f"[ACCEPTANCE] Company {key.upper()} MST {sample['mst']}: scope, UI upload and worker PASS", flush=True)
                finally:
                    page.close()

            for sample in samples:
                for other in samples:
                    if other is sample:
                        continue
                    headers = sample["headers"]
                    assert ctl.get(f"/documents/{other['doc']}", headers=headers).status == 404
                    assert ctl.get(f"/batches/{other['batch']}/manifest", headers=headers).status == 404
                    upload = ctl.post(f"/batches/{other['batch']}/documents",
                        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
                        multipart={"file": {"name": sample["file"].name, "mimeType": "application/xml", "buffer": sample["file"].read_bytes()}})
                    assert upload.status == 404, upload.text()
            print("[ACCEPTANCE] All six cross-company read/upload attempts denied.", flush=True)
        finally:
            ctl.dispose()
            browser.close()
