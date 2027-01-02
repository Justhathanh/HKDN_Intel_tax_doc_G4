"""Opt-in localhost web acceptance using the actual synthetic A/B/C input packs.
Docker API/worker run with real OCR in an isolated DB; UI is Vite + Playwright.
"""
import hashlib
import csv
import io
from zipfile import ZipFile
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from tests.test_e2e_frontend_playwright import (_free_port, _wait_http, _api_login, _ui_login,
    _launch_browser, _observe, PW_PASSWORD, playwright_sync, FRONTEND_DIR)

ROOT = Path(__file__).resolve().parents[1]
MSTS = {"a": "9911112222", "b": "9922223333", "c": "9933334444-002"}
TYPES = ("tax_invoice", "sales_invoice", "adjustment_invoice", "replacement_invoice", "state_budget_payment",
         "tax_notice", "fee_receipt", "pit_withholding")

@pytest.fixture(scope="module")
def docker_localhost():
    if not os.getenv("THTAX_ACCEPTANCE_ROOT") or not os.getenv("THTAX_ACCEPTANCE_DOCKER_IMAGE"):
        pytest.skip("Opt-in dataset acceptance requires Docker image and dataset path")
    docker = shutil.which("docker")
    if not docker or not (FRONTEND_DIR / "node_modules").exists(): pytest.skip("Docker and frontend dependencies required")
    api_port, fe_port = _free_port(), _free_port()
    api, fe = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{fe_port}"
    name = "thtax-web-acceptance-" + uuid.uuid4().hex[:10]
    seed = ("from app.db import Base,engine; from scripts.seed_demo_accounts import seed_database,set_local_passwords; "
            "Base.metadata.create_all(engine); seed_database(); set_local_passwords(" + repr(PW_PASSWORD) + ")")
    script = "python -c " + "'" + seed.replace("'", "'\"'\"'") + "'" + " && (python -m app.worker & exec uvicorn app.main:app --host 0.0.0.0 --port 8000)"
    env = {"DATABASE_URL":"sqlite:////tmp/acceptance.db", "ORIGINALS_DIR":"/tmp/acceptance-originals", "OCR_ENABLED":"1",
           "GOOGLE_SHEETS_MOCK":"1", "AUTH_JWT_SECRET":"isolated-acceptance-test-signing-secret-only-2027", "AUTH_JWKS_URL":"", "AUTH_DEV_LOGIN":"0",
           "CORS_ORIGINS":fe, "QUEUE_POLL_INTERVAL":"0.2"}
    args = [docker,"run","--rm","--name",name,"-p",f"127.0.0.1:{api_port}:8000",
            "--mount",f"type=bind,source={ROOT / 'app'},target=/srv/app,readonly"]
    for key,value in env.items(): args += ["-e",f"{key}={value}"]
    args += [os.environ["THTAX_ACCEPTANCE_DOCKER_IMAGE"],"sh","-c",script]
    be = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    frontend = subprocess.Popen([shutil.which("node") or "node",str(FRONTEND_DIR / "node_modules/vite/bin/vite.js"),
        "--host","127.0.0.1","--port",str(fe_port)], cwd=str(FRONTEND_DIR), env={**os.environ,"VITE_API":api},
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        _wait_http(api+"/openapi.json",timeout=60); _wait_http(fe,timeout=60)
        yield api,fe
    finally:
        frontend.terminate(); frontend.wait(timeout=10)
        subprocess.run([docker,"stop",name],capture_output=True,timeout=30)
        if be.poll() is None: be.terminate()
        be.wait(timeout=10)


def _samples(root, company):
    folder=root/f"thtax-company-{company}"
    manifest=json.loads((folder/"manifest.json").read_text(encoding="utf-8"))
    assert manifest["synthetic"]
    items=manifest["samples"]
    def pick(predicate):
        row=next(item for item in items if predicate(item["input_path"]))
        f=folder/row["input_path"]; assert hashlib.sha256(f.read_bytes()).hexdigest()==row["sha256"]
        return f
    result={}
    duplicate=next(x for x in items if "duplicated_" in x["input_path"])
    original=next(x for x in items if x["sha256"]==duplicate["sha256"] and "duplicated_" not in x["input_path"])
    result["tax_invoice"]=pick(lambda n:n==original["input_path"])
    for typ in TYPES[1:]:
        extension=".jpg" if typ=="pit_withholding" and company=="a" else ".png" if typ=="pit_withholding" and company=="b" else ".pdf"
        result[typ]=pick(lambda n,typ=typ,ext=extension:n.startswith("inputs/"+typ) and n.endswith(ext))
    result["mixed"]=pick(lambda n:n.startswith("inputs/mixed") and n.endswith(".pdf"))
    result["unknown"]=pick(lambda n:n.startswith("inputs/unknown_documents/") and n.endswith(".pdf"))
    result["invalid"]=pick(lambda n:n.startswith("inputs/Invalid/invalid_input") and n.endswith(".xml"))
    result["unsupported_xml"]=pick(lambda n:n.startswith("inputs/Invalid/sales_invoice") and n.endswith(".xml"))
    result["duplicate"]=pick(lambda n:n==duplicate["input_path"])
    full = next((p for p in root.glob(f"thtax-company-{company}-*.zip") if not p.name.endswith("-upload.zip")), None)
    if full is not None:
        with ZipFile(full) as z:
            index = list(csv.DictReader(io.StringIO(z.read("dataset/dataset_index.csv").decode("utf-8-sig"))))
        for case in ("wrong_entity", "business_invalid_invalid_vat_rate", "business_invalid_missing_buyer_name", "business_invalid_negative_qty"):
            entry = next(x for x in index if x["case"] == case)
            result[case] = pick(lambda n, wanted=entry["input_path"]:n==wanted)
    return result


def test_localhost_dataset_company_workflows(docker_localhost):
    root=Path(os.environ["THTAX_ACCEPTANCE_ROOT"])
    api,fe=docker_localhost
    with playwright_sync.sync_playwright() as p:
        browser=_launch_browser(p); ctl=p.request.new_context(base_url=api)
        scopes={}
        try:
            for idx,company in enumerate("abc",1):
                user=f"demo.requester{idx}"; h={"Authorization":"Bearer "+_api_login(api,user,PW_PASSWORD)}
                scopes[company]={"user":user,"headers":h,"scope":ctl.get("/me",headers=h).json()["engagements"][0]}
            for company in "abc":
                rec=scopes[company]; user,h,scope=rec["user"],rec["headers"],rec["scope"]; cid,eng=scope["client_id"],scope["engagement_id"]
                files=_samples(root,company); rec["files"]=files
                page=browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB")=="1")
                try:
                    _ui_login(page,fe,user,PW_PASSWORD);page.get_by_role("navigation").get_by_role("link",name="Tiếp nhận chứng từ").click()
                    customer=page.locator("select").nth(0); customer.locator("option").nth(1).wait_for(state="attached")
                    assert customer.locator("option").count()==2 and MSTS[company] in customer.locator("option").nth(1).inner_text()
                    customer.select_option(cid);page.locator("select").nth(1).select_option(eng)
                    # Actual browser upload; original before duplicate in the same batch.
                    page.locator('input[type="file"]').set_input_files([str(f) for f in files.values()])
                    with page.expect_response(lambda r:r.url.endswith("/batches") and r.request.method=="POST") as batch:
                        page.get_by_role("button",name="Tạo batch và gửi chứng từ").click();page.locator(".confirmation-dialog button").last.click()
                    assert batch.value.status==201
                    bid=batch.value.json()["id"];rec["batch"]=bid
                    # Confirm all receipts and wait for the real Docker OCR worker, not fabricated statuses.
                    deadline=time.monotonic()+180
                    while time.monotonic()<deadline:
                        items=ctl.get(f"/batches/{bid}/manifest",headers=h).json()["items"]
                        if len(items)==len(files):
                            ids={item["document_id"] for item in items if item.get("document_id")}
                            jobs=[ctl.get(f"/documents/{doc}/jobs",headers=h).json().get("latest") or {} for doc in ids]
                            if all(j.get("status") in {"succeeded","dead_letter","failed"} for j in jobs):break
                        time.sleep(.6)
                    else: pytest.fail(f"Worker timeout for company {company}")
                    items=ctl.get(f"/batches/{bid}/manifest",headers=h).json()["items"]
                    receipts={item["file_name"]:item for item in items}
                    states={}
                    for key,file in files.items():
                        item=receipts[file.name]; doc=item.get("document_id")
                        if doc:
                            detail=ctl.get(f"/documents/{doc}/review",headers=h)
                            assert detail.status==200, detail.text();states[key]=detail.json()
                        print(f"[WEB] {company.upper()} {key}: {item['outcome']} {item.get('reason')} {states.get(key,{}).get('document_type')} {states.get(key,{}).get('blocking')}",flush=True)
                    assert receipts[files["duplicate"].name]["outcome"]=="duplicate"
                    assert receipts[files["invalid"].name]["outcome"]=="rejected"
                    assert states["mixed"]["document_type"]=="MIXED" and "document_type_identified" in states["mixed"]["blocking"]
                    assert receipts[files["unknown"].name]["outcome"]=="accepted" and states["unknown"]["document_type"]=="unknown"
                    assert receipts[files["unsupported_xml"].name]["reason"]=="xml_unsupported_variant"
                    if "wrong_entity" in files:
                        assert receipts[files["wrong_entity"].name]["reason"]=="ownership_mismatch"
                        expectations = {"business_invalid_invalid_vat_rate":"vat_rate_supported", "business_invalid_missing_buyer_name":"buyer_identity_complete", "business_invalid_negative_qty":"line_quantity_non_negative"}
                        for case, rule in expectations.items():
                            assert rule in states[case]["blocking"], (company,case,states[case]["blocking"])
                    for typ in TYPES:
                        assert receipts[files[typ].name]["outcome"]=="accepted",(company,typ,receipts[files[typ].name])
                        if typ!="tax_invoice": assert states[typ]["document_type"]==typ,(company,typ,states[typ].get("document_type"))
                    for typ in ("sales_invoice", "adjustment_invoice", "replacement_invoice", "tax_notice", "fee_receipt"):
                        assert not states[typ]["blocking"], (company, typ, states[typ]["blocking"])
                    mixed_denied=ctl.post(f"/batches/{bid}/documents/{receipts[files['mixed'].name]['document_id']}/triage",headers=h,data={"decision":"ACCEPT"})
                    assert mixed_denied.status==409,mixed_denied.text()
                    dialog=page.get_by_role("dialog")
                    # Verify actual MIXED classification is visible in the browser after refresh.
                    dialog.get_by_role("button",name="Làm mới",exact=True).click()
                    dialog.get_by_role("button",name=files["mixed"].name).click()
                    playwright_sync.expect(dialog.get_by_text("Nhiều loại chứng từ",exact=True).first).to_be_visible(timeout=15000)
                    dialog.get_by_role("button",name=files["unsupported_xml"].name).click()
                    playwright_sync.expect(dialog.get_by_text("XML không thuộc chuẩn hóa đơn HDon hỗ trợ",exact=False).first).to_be_visible(timeout=15000)
                    _observe(page,f"Requester {company.upper()} - mixed blocked and input category coverage")
                    # Pick a genuinely clean document from this dataset (never skip validation).
                    eligible=next((typ for typ in TYPES if states[typ].get("document_verdict")=="passed" and not states[typ].get("blocking") and not states[typ].get("warnings")),None)
                    assert eligible is not None, f"No clean document for {company}"
                    chosen=files[eligible];rec["doc"]=receipts[chosen.name]["document_id"];rec["chosen"]=chosen.name
                    dialog.get_by_role("button",name=chosen.name).click()
                    row=dialog.locator(".g97-file-row").filter(has_text=chosen.name)
                    row.locator(".g97-file-checkbox input").check(timeout=10000)
                    dialog.get_by_role("combobox").select_option("ACCEPT")
                    dialog.get_by_role("button",name="Chuyển sang Reviewer · Sẵn sàng xem xét").click()
                    page.locator(".confirmation-dialog button").last.click()
                    dialog.get_by_text("Đã lưu quyết định cho 1/1 chứng từ được chọn.").wait_for(timeout=10000)
                finally:page.close()
            # All requesters must be unable to view, read or append across other clients.
            for key,rec in scopes.items():
                for other,other_rec in scopes.items():
                    if key==other:continue
                    assert ctl.get(f"/documents/{other_rec['doc']}",headers=rec["headers"]).status==404
                    assert ctl.get(f"/batches/{other_rec['batch']}/manifest",headers=rec["headers"]).status==404
                    assert ctl.post("/batches",headers=rec["headers"],data={"client_id":other_rec["scope"]["client_id"],"engagement_id":other_rec["scope"]["engagement_id"]}).status==404
            reviewer=browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB")=="1")
            manager=browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB")=="1")
            try:
                _ui_login(reviewer,fe,"demo.reviewer",PW_PASSWORD)
                reviewer.get_by_role("navigation").get_by_role("link",name="Kiểm duyệt & OCR").click()
                _ui_login(manager,fe,"demo.manager",PW_PASSWORD)
                manager.get_by_role("navigation").get_by_role("link",name="Phê duyệt chứng từ").click()
                for company,rec in scopes.items():
                    cid,eng,bid=rec["scope"]["client_id"],rec["scope"]["engagement_id"],rec["batch"]
                    reviewer.bring_to_front();reviewer.locator(".review-filters select").nth(0).select_option(cid)
                    reviewer.locator(".review-filters select").nth(1).select_option(eng)
                    b=reviewer.locator(".review-filters select").nth(2);b.locator(f'option[value="{bid}"]').wait_for(state="attached");b.select_option(bid)
                    reviewer.get_by_role("row").filter(has_text=rec["chosen"]).get_by_role("button",name="Kiểm duyệt").click()
                    reviewer.get_by_label("Ghi chú / Lý do xử lý").fill("Acceptance reviewed original")
                    with reviewer.expect_response(lambda r:r.url.endswith("/submit-review") and r.request.method=="POST") as submitted:
                        reviewer.get_by_role("button",name="Xác nhận và gửi Manager").click();reviewer.locator(".confirmation-dialog button").last.click()
                    assert submitted.value.status==200,submitted.value.text()
                    manager.bring_to_front();manager.locator(".manager-approval-filters select").nth(0).select_option(cid)
                    manager.locator(".manager-approval-filters select").nth(1).select_option(eng)
                    b=manager.locator(".manager-approval-filters select").nth(2);b.locator(f'option[value="{bid}"]').wait_for(state="attached");b.select_option(bid)
                    manager.get_by_role("row").filter(has_text=rec["chosen"]).get_by_role("checkbox").check()
                    with manager.expect_response(lambda r:r.url.endswith(f"/batches/{bid}/approve") and r.request.method=="POST") as approved:
                        manager.get_by_role("button",name="Phê duyệt 1 chứng từ đủ điều kiện").click();manager.locator(".confirmation-dialog button").last.click()
                    assert approved.value.status==200,approved.value.text()
                    requester=browser.new_page(no_viewport=os.getenv("THTAX_SHOW_WEB")=="1",accept_downloads=True)
                    try:
                        _ui_login(requester,fe,rec["user"],PW_PASSWORD);requester.get_by_role("navigation").get_by_role("link",name="Xuất dữ liệu",exact=True).click()
                        b=requester.locator(".manager-approval-filters select").nth(0);b.locator(f'option[value="{bid}"]').wait_for(state="attached");b.select_option(bid)
                        requester.get_by_label("Định dạng").select_option("json")
                        with requester.expect_response(lambda r:r.url.endswith("/exports") and r.request.method=="POST") as exported:
                            requester.get_by_role("button",name="Tạo Export Job").click();requester.locator(".confirmation-dialog button").last.click()
                        job=exported.value.json();assert exported.value.status==201 and job["status"]=="completed" and job["document_ids"]==[rec["doc"]]
                        with requester.expect_download() as download:
                            requester.get_by_role("row").filter(has_text=job["id"]).get_by_role("button",name="Tải xuống").click()
                        assert download.value.suggested_filename.endswith(".json")
                        requester.get_by_label("Định dạng").select_option("google_sheets")
                        with requester.expect_response(lambda r:r.url.endswith("/exports") and r.request.method=="POST") as sheets:
                            requester.get_by_role("button",name="Tạo Export Job").click();requester.locator(".confirmation-dialog button").last.click()
                        sheet=sheets.value.json();assert sheets.value.status==201 and sheet["status"]=="completed" and sheet["mode"]=="mock"
                        assert sheet["document_ids"]==[rec["doc"]] and not sheet["reconciliation"]["mismatch"]
                        selector=requester.locator(".manager-approval-filters select").nth(2)
                        selector.locator(f'option[value="{sheet["spreadsheet_id"]}"]').wait_for(state="attached")
                        selector.select_option(sheet["spreadsheet_id"])
                        with requester.expect_response(lambda r:r.url.endswith("/exports") and r.request.method=="POST") as appended:
                            requester.get_by_role("button",name="Tạo Export Job").click();requester.locator(".confirmation-dialog button").last.click()
                        repeat=appended.value.json();assert appended.value.status==201 and repeat["status"]=="completed"
                        assert repeat["spreadsheet_id"]==sheet["spreadsheet_id"] and repeat["reconciliation"]["already_present"]==[rec["doc"]]
                        rec["spreadsheet_id"]=sheet["spreadsheet_id"]
                        _observe(requester,f"Requester {company.upper()} - JSON download and Sheets mock append")

                    finally:requester.close()
                for key,rec in scopes.items():
                    for other,other_rec in scopes.items():
                        if key==other:continue
                        denied=ctl.post("/exports",headers=rec["headers"],data={"batch_id":rec["batch"],"format":"google_sheets","spreadsheet_id":other_rec["spreadsheet_id"]})
                        assert denied.status==404,denied.text()
            finally:reviewer.close();manager.close()
        finally:ctl.dispose();browser.close()
