"""G4T-33, G4T-112: Manager duyệt cả lô / một phần, trả hồ sơ có lý do, chặn tự duyệt, RBAC và audit."""
import uuid

import pytest
from sqlalchemy import select

from app import approval_api, main, review_api
from app.db import SessionLocal
from app.domain_models import ApprovalRecord, AuditLog, BatchApproval, ExtractedField, ExtractionRun, ReviewChange
from app.models import Document, Submission, UserEngagementRole
from app.worker import process_one
from tests.authz_world import INVOICE_1, bearer, build_world, clean_copy, invoice, upload


def _drain():
    while process_one(SessionLocal, main.store, worker_id="w-approval"):
        pass


def _submit(api, document_id: str, user: str = "rev-a"):
    with SessionLocal() as db:
        doc = db.get(Document, document_id)
        batch_id = doc.batch_id
        requester = doc.uploaded_by
    # Requester must inspect extraction and explicitly accept before Reviewer receives it.
    triage = api.post(f"/batches/{batch_id}/documents/{document_id}/triage",
                      json={"decision": "ACCEPT"}, headers=bearer(requester))
    assert triage.status_code == 200, triage.text
    r = api.post(f"/documents/{document_id}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                 headers=bearer(user))
    assert r.status_code == 200, r.text


@pytest.fixture()
def world(api):
    """doc_req_a và doc_ok2 (hai hóa đơn sạch) đã review. doc_req_a2 (INVOICE_3) còn lỗi chặn của G4T-29/G4T-30
    với khách hàng A nên không gửi Manager được (CI 18/12)."""
    w = build_world(api)
    r = upload(api, "req-a2", w["batch_a1"], "hd_0000046.xml", clean_copy("0000046"))
    assert r.status_code == 201, r.text
    w["doc_ok2"] = r.json()["document_id"]
    _drain()
    _submit(api, w["doc_req_a"])
    _submit(api, w["doc_ok2"])
    return w


def _doc(document_id: str) -> Document:
    with SessionLocal() as db:
        return db.get(Document, document_id)


def _audits(entity_id: str, action: str) -> list[AuditLog]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.entity_id == entity_id, AuditLog.action == action)
                               .order_by(AuditLog.created_at)))


def test_summary_lists_pending_and_exceptions(api, world):
    body = api.get(f"/batches/{world['batch_a1']}/approval-summary", headers=bearer("mgr-a")).json()
    pending = {p["document_id"]: p for p in body["pending"]}
    assert set(pending) == {world["doc_req_a"], world["doc_ok2"]}
    assert all(p["eligible"] and p["reviewed_by"] == ["rev-a"] for p in pending.values())
    assert [(e["document_id"], e["reason"]) for e in body["exceptions"]] == [(world["doc_dlq"], "processing_error")]
    assert body["counts"]["by_review_status"]["WAITING_MANAGER_APPROVAL"] == 2


@pytest.mark.parametrize("user, status", [("rev-a", 403), ("req-a", 403), ("mgr-a-e2", 404), ("mgr-b", 404),
                                          ])
def test_only_manager_of_engagement_approves(api, world, user, status):
    batch = world["batch_a1"]
    assert api.get(f"/batches/{batch}/approval-summary", headers=bearer(user)).status_code == status
    r = api.post(f"/batches/{batch}/approve", json={}, headers=bearer(user))
    assert r.status_code == status
    r = api.post(f"/batches/{batch}/return", json={"document_ids": [world["doc_req_a"]], "to": "reviewer",
                                                   "reason": "x"}, headers=bearer(user))
    assert r.status_code == status
    assert _doc(world["doc_req_a"]).review_status == "WAITING_MANAGER_APPROVAL"


def test_administrator_can_access_every_engagement_approval_queue(api, world):
    response = api.get("/approvals/pending", headers=bearer("admin-1"))
    assert response.status_code == 200, response.text
    assert any(item["document_id"] == world["doc_req_a"] for item in response.json()["items"])


def test_approve_whole_batch_records_approved_and_excluded(api, world):
    r = api.post(f"/batches/{world['batch_a1']}/approve", json={"note": "Đủ hồ sơ quý 1"}, headers=bearer("mgr-a"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body["document_ids"]) == {world["doc_req_a"], world["doc_ok2"]}
    assert {(e["document_id"], e["reason"]) for e in body["excluded"]} == {
        (world["doc_dlq"], "processing_error"), (world["doc_req_a2"], "not_reviewed")}
    assert _doc(world["doc_req_a"]).review_status == "APPROVED"
    assert _doc(world["doc_dlq"]).review_status is None
    with SessionLocal() as db:
        records = db.scalars(select(ApprovalRecord).where(ApprovalRecord.decision == "approved")).all()
        assert {r.document_id for r in records} == set(body["document_ids"])
        assert all(r.actor == "mgr-a" and r.reason == "Đủ hồ sơ quý 1" for r in records)
        row = db.get(BatchApproval, body["id"])
        assert (row.engagement_id, row.decision, row.correlation_id) == ("E1", "approved", body["correlation_id"])
    audit = _audits(world["batch_a1"], "batch_approved")[-1]
    assert audit.correlation_id == body["correlation_id"]
    assert audit.after_data["outcome"] == "success" and audit.after_data["excluded"] == body["excluded"]
    changes = _audits(world["doc_req_a"], "review_status_changed")
    assert changes[-1].after_data["before"]["review_status"] == "WAITING_MANAGER_APPROVAL"
    assert changes[-1].after_data["after"]["review_status"] == "APPROVED"


def test_partial_approval(api, world):
    other = str(uuid.uuid4())
    r = api.post(f"/batches/{world['batch_a1']}/approve",
                 json={"document_ids": [world["doc_req_a"], world["doc_dlq"], other]}, headers=bearer("mgr-a"))
    body = r.json()
    assert body["document_ids"] == [world["doc_req_a"]]
    assert {(e["document_id"], e["reason"]) for e in body["excluded"]} == {
        (world["doc_dlq"], "not_reviewed"), (other, "not_in_batch")}
    assert _doc(world["doc_ok2"]).review_status == "WAITING_MANAGER_APPROVAL"

    # duyệt lại hồ sơ đã duyệt: không có gì để duyệt
    r = api.post(f"/batches/{world['batch_a1']}/approve", json={"document_ids": [world["doc_req_a"]]},
                 headers=bearer("mgr-a"))
    assert r.status_code == 409 and r.json()["error_code"] == "nothing_to_approve"
    assert _audits(world["batch_a1"], "batch_approved")[-1].after_data["outcome"] == "conflict"


def test_blocking_validation_is_never_approved(api, world):
    bad = invoice(INVOICE_1).replace(b"<TgTTTBSo>49500000", b"<TgTTTBSo>49600000")
    doc_id = upload(api, "req-a", world["batch_a1"], "lech.xml", bad).json()["document_id"]
    _drain()
    with SessionLocal() as db:  # giả lập dữ liệu sai lệch: hồ sơ còn lỗi chặn nhưng đang chờ duyệt
        db.get(Document, doc_id).review_status = "WAITING_MANAGER_APPROVAL"
        db.commit()
    body = api.post(f"/batches/{world['batch_a1']}/approve", json={}, headers=bearer("mgr-a")).json()
    assert doc_id not in body["document_ids"]
    assert {"document_id": doc_id, "reason": "validation_blocking"} in body["excluded"]


def test_manager_cannot_approve_own_submission(api, world):
    # Manager không có quyền upload/triage. Seed một legacy submission do Manager tạo
    # để giữ kiểm thử phòng vệ self-approval ở tầng approval.
    data = invoice(INVOICE_1) + b"\n<!-- legacy manager submission -->\n"
    r = upload(api, "req-a", world["batch_a1"], "legacy_manager_submission.xml", data)
    assert r.status_code == 201, r.text
    doc_id = r.json()["document_id"]
    _drain()
    triage = api.post(f"/batches/{world['batch_a1']}/documents/{doc_id}/triage",
                      json={"decision": "ACCEPT"}, headers=bearer("req-a"))
    assert triage.status_code == 200, triage.text
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        submission = db.scalar(select(Submission).where(
            Submission.batch_id == world["batch_a1"], Submission.document_id == doc_id))
        submission.actor = "mgr-a"
        db.commit()
    submitted = api.post(f"/documents/{doc_id}/submit-review",
                         json={"outcome": "WAITING_MANAGER_APPROVAL"}, headers=bearer("rev-a"))
    assert submitted.status_code == 200, submitted.text
    summary = api.get(f"/batches/{world['batch_a1']}/approval-summary", headers=bearer("mgr-a")).json()
    mine = next(p for p in summary["pending"] if p["document_id"] == doc_id)
    assert (mine["eligible"], mine["ineligible_reason"]) == (False, "self_submitted")
    r = api.post(f"/batches/{world['batch_a1']}/approve", json={"document_ids": [doc_id]}, headers=bearer("mgr-a"))
    assert r.status_code == 409
    assert _doc(doc_id).review_status == "WAITING_MANAGER_APPROVAL"


def test_return_to_reviewer_requires_reason_and_reopens_review(api, world):
    url = f"/batches/{world['batch_a1']}/return"
    r = api.post(url, json={"document_ids": [world["doc_req_a"]], "to": "reviewer", "reason": ""},
                 headers=bearer("mgr-a"))
    assert r.status_code == 422
    r = api.post(url, json={"document_ids": [world["doc_req_a"]], "to": "reviewer", "reason": "Sai ngày lập"},
                 headers=bearer("mgr-a"))
    assert r.status_code == 200 and r.json()["returned_to"] == "reviewer"
    doc = _doc(world["doc_req_a"])
    assert (doc.review_status, doc.review_queue) == ("RETURNED", "NEEDS_CORRECTION")
    with SessionLocal() as db:
        rec = db.scalar(select(ApprovalRecord).where(ApprovalRecord.decision == "returned"))
        assert (rec.document_id, rec.reason) == (world["doc_req_a"], "Sai ngày lập")
    detail = api.get(f"/documents/{world['doc_req_a']}/review", headers=bearer("rev-a")).json()
    assert any(change["field_name"] == "__manager_note__" and change["reason"] == "Sai ngày lập"
               for change in detail["changes"])
    # Reviewer sửa tiếp, xác nhận lại và mới được gửi Manager.
    ready = api.post(f"/documents/{world['doc_req_a']}/ready-for-review",
                     json={"reason": "Đã xử lý nội dung Manager trả về"}, headers=bearer("rev-a"))
    assert ready.status_code == 200, ready.text
    assert api.post(f"/documents/{world['doc_req_a']}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                    headers=bearer("rev-a")).status_code == 200


def test_return_to_requester(api, world):
    r = api.post(f"/batches/{world['batch_a1']}/return",
                 json={"document_ids": [world["doc_req_a"]], "to": "requester", "reason": "Gửi bản có chữ ký"},
                 headers=bearer("mgr-a"))
    assert r.status_code == 200
    items = api.get("/review-queues/NEEDS_RESUBMISSION", headers=bearer("req-a")).json()["items"]
    assert [i["document_id"] for i in items] == [world["doc_req_a"]]
    detail = api.get(f"/documents/{world['doc_req_a']}/review", headers=bearer("req-a")).json()
    assert any(change["field_name"] == "__manager_note__" and change["reason"] == "Gửi bản có chữ ký"
               for change in detail["changes"])


def test_return_only_documents_waiting_for_approval(api, world):
    r = api.post(f"/batches/{world['batch_a1']}/return",
                 json={"document_ids": [world["doc_req_a"], world["doc_dlq"]], "to": "reviewer", "reason": "x"},
                 headers=bearer("mgr-a"))
    assert r.status_code == 409
    assert _doc(world["doc_req_a"]).review_status == "WAITING_MANAGER_APPROVAL"  # không đổi gì
    r = api.post(f"/batches/{world['batch_a1']}/return",
                 json={"document_ids": [world["doc_b"]], "to": "reviewer", "reason": "x"}, headers=bearer("mgr-a"))
    assert r.status_code == 404  # hồ sơ của khách hàng khác không nằm trong lô


def test_decision_history(api, world):
    api.post(f"/batches/{world['batch_a1']}/approve", json={"document_ids": [world["doc_req_a"]]},
             headers=bearer("mgr-a"))
    rows = api.get(f"/batches/{world['batch_a1']}/approvals", headers=bearer("rev-a")).json()
    assert [r["decision"] for r in rows] == ["approved"]
    assert api.get(f"/batches/{world['batch_a1']}/approvals", headers=bearer("req-a")).status_code == 403


# ---------------------------------------------------------------- G4T-112: phiên bản dữ liệu, trùng định danh, retry

def _approve(api, world, user="mgr-a", **body):
    return api.post(f"/batches/{world['batch_a1']}/approve", json=body, headers=bearer(user))


def _pending(api, world, document_id, user="mgr-a"):
    body = api.get(f"/batches/{world['batch_a1']}/approval-summary", headers=bearer(user)).json()
    return next(p for p in body["pending"] if p["document_id"] == document_id)


def _assert_refused(api, world, response, document_id, reason):
    """409 nêu lý do từng hồ sơ, có audit, và hồ sơ giữ nguyên trạng thái chờ duyệt."""
    assert response.status_code == 409, response.text
    assert response.json()["details"]["excluded"] == [{"document_id": document_id, "reason": reason}]
    audit = _audits(world["batch_a1"], "batch_approved")[-1]
    assert audit.correlation_id == response.headers["X-Correlation-ID"]
    assert (audit.after_data["outcome"], audit.after_data["excluded"]) == (
        "conflict", [{"document_id": document_id, "reason": reason}])
    assert _doc(document_id).review_status == "WAITING_MANAGER_APPROVAL"


@pytest.mark.parametrize("change, reason", [("value", "version_mismatch"), ("run", "version_mismatch"),
                                            ("legacy", "version_missing")])
def test_approval_is_bound_to_submitted_version(api, world, change, reason):
    doc_id = world["doc_req_a"]
    before = _pending(api, world, doc_id)
    assert before["eligible"] and before["data_version"] == before["submitted_version"]
    with SessionLocal() as db:  # dữ liệu đổi sau khi Reviewer gửi, không đi qua API review
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id))
        field = db.scalar(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id,
                                                       ExtractedField.field_name == "buyer_name"))
        if change == "value":
            field.corrected_value = "Tên khác"
        elif change == "run":  # chạy lại trích xuất: cùng giá trị nhưng là lần trích xuất khác
            db.add(ExtractionRun(client_id=run.client_id, document_id=doc_id, job_id=run.job_id, status="succeeded",
                                 extractor_name=run.extractor_name, metadata_json=run.metadata_json))
        else:
            for row in db.scalars(select(ReviewChange).where(ReviewChange.field_name == "__submitted_version__")):
                db.delete(row)
        db.commit()
    assert _pending(api, world, doc_id)["ineligible_reason"] == reason
    _assert_refused(api, world, _approve(api, world, document_ids=[doc_id]), doc_id, reason)
    if change == "run":
        return
    # Đường ra: trả về Reviewer, gửi lại thì duyệt được đúng phiên bản mới.
    r = api.post(f"/batches/{world['batch_a1']}/return", headers=bearer("mgr-a"),
                 json={"document_ids": [doc_id], "to": "reviewer", "reason": "Dữ liệu đã đổi"})
    assert r.status_code == 200, r.text
    for path, body in (("ready-for-review", {"reason": "Đã đối chiếu lại"}),
                       ("submit-review", {"outcome": "WAITING_MANAGER_APPROVAL"})):
        r = api.post(f"/documents/{doc_id}/{path}", json=body, headers=bearer("rev-a"))
        assert r.status_code == 200, r.text
    assert "__submitted_version__" not in {c["field_name"] for c in r.json()["changes"]}
    current = r.json()["data_version"]
    assert (current != before["data_version"]) is (change == "value")
    if change == "value":  # màn hình cũ của Manager vẫn giữ phiên bản trước
        stale = _approve(api, world, document_ids=[doc_id], expected_versions={doc_id: before["data_version"]})
        _assert_refused(api, world, stale, doc_id, "stale_version")
    r = _approve(api, world, document_ids=[doc_id], expected_versions={doc_id: current})
    assert r.status_code == 200, r.text
    assert _audits(world["batch_a1"], "batch_approved")[-1].after_data["versions"] == {doc_id: current}


def _twin(api, world, user="req-a", batch="batch_a1"):
    """Chứng từ khác nội dung nhưng cùng MST người bán, ký hiệu và số với doc_req_a."""
    data = invoice(INVOICE_1).replace(b"</HDon>", b"<!-- ban khac --></HDon>")
    assert data != invoice(INVOICE_1)
    r = upload(api, user, world[batch], "trung_so.xml", data)
    assert r.status_code == 201, r.text
    _drain()
    return r.json()["document_id"]


def test_identity_collision_needs_override_with_reason(api, world):
    doc_id, twin = world["doc_req_a"], _twin(api, world)
    assert _pending(api, world, doc_id)["eligible"]  # bản kia chưa được Requester tiếp nhận nên chưa tính
    _submit(api, twin)
    for mine, other in ((doc_id, twin), (twin, doc_id)):
        item = _pending(api, world, mine)
        assert (item["eligible"], item["ineligible_reason"], item["needs_override"]) == (False, "identity_collision", True)
        assert [(c["document_id"], c["same_amount"]) for c in item["identity_collisions"]] == [(other, True)]
    _assert_refused(api, world, _approve(api, world, document_ids=[twin]), twin, "identity_collision")
    # Duyệt cả lô không tự chọn bản nào trong hai bản trùng.
    whole = _approve(api, world)
    assert whole.json()["document_ids"] == [world["doc_ok2"]]
    override = {"document_id": twin, "reason": "  "}
    assert _approve(api, world, document_ids=[twin], identity_overrides=[override]).status_code == 422
    assert _approve(api, world, "rev-a", document_ids=[twin], identity_overrides=[]).status_code == 403

    override["reason"] = "Bản này là bản người bán phát hành lại"
    r = _approve(api, world, document_ids=[twin], identity_overrides=[override])
    assert r.status_code == 200, r.text
    assert (_doc(twin).review_status, _doc(doc_id).review_status) == ("APPROVED", "WAITING_MANAGER_APPROVAL")
    audit, = _audits(twin, "identity_collision_overridden")
    assert (audit.actor, audit.correlation_id) == ("mgr-a", r.json()["correlation_id"])
    assert audit.after_data["conflicting_document_ids"] == [doc_id]
    assert override["reason"] not in str(audit.after_data)  # audit chỉ giữ mã, lý do nằm trong lịch sử review
    history = api.get(f"/documents/{twin}/review", headers=bearer("mgr-a")).json()["changes"]
    note = next(c for c in history if c["field_name"] == "__identity_override__")
    assert (note["id"], note["reason"], note["actor"]) == (audit.after_data["review_change_id"], override["reason"], "mgr-a")
    assert _pending(api, world, doc_id)["ineligible_reason"] == "identity_collision"  # bản còn lại vẫn phải xét riêng


def test_collision_outside_scope_is_reported_without_identity(api, world):
    twin = _twin(api, world, "req-a-e2", "batch_a2")
    r = api.post(f"/batches/{world['batch_a2']}/documents/{twin}/triage", json={"decision": "ACCEPT"},
                 headers=bearer("req-a-e2"))
    assert r.status_code == 200, r.text
    item = _pending(api, world, world["doc_req_a"])
    assert item["ineligible_reason"] == "identity_collision"
    assert item["identity_collisions"] == [
        {"document_id": None, "file_name": None, "review_status": None, "same_amount": None}]


def test_person_who_submitted_review_cannot_approve(api, world):
    """Hồ sơ do người khác nhận trước, nhưng người bấm gửi Manager vẫn là người review."""
    doc_id = world["doc_req_a"]
    with SessionLocal() as db:
        db.scalar(select(ReviewChange).where(ReviewChange.field_name == "__submitted_version__", ReviewChange.new_value
                                             == _pending(api, world, doc_id)["data_version"])).actor = "mgr-a"
        db.commit()
    _assert_refused(api, world, _approve(api, world, document_ids=[doc_id]), doc_id, "self_reviewed")


def test_manager_retries_failed_processing_from_summary(api, world):
    def failed():
        body = api.get(f"/batches/{world['batch_a1']}/approval-summary", headers=bearer("mgr-a")).json()
        return next((e for e in body["exceptions"] if e["document_id"] == world["doc_dlq"]), None)

    item = failed()
    assert (item["can_retry"], item["can_reprocess"], item["error_code"]) == (True, False, "internal_error")
    assert api.post(f"/jobs/{item['job_id']}/retry", headers=bearer("rev-a")).status_code == 403
    assert _audits(item["job_id"], "job_retried")[-1].after_data["outcome"] == "denied"
    assert api.post(f"/jobs/{item['job_id']}/retry", headers=bearer("mgr-a")).status_code == 201
    assert (failed()["can_retry"], failed()["job_status"]) == (False, "queued")
    _drain()
    assert failed() is None and _doc(world["doc_dlq"]).review_queue is None  # về lại bước Requester tiếp nhận
    again = api.post(f"/jobs/{item['job_id']}/retry", headers=bearer("mgr-a"))
    assert (again.status_code, again.json()["error_code"]) == (409, "job_not_retryable")


# ---------------------------------------------------------------- Administrator can thiệp khi có sự cố (chốt 31/12)

def _admin_calls(api, w) -> dict:
    """Mọi API của hai module, không kèm lý do: (URL, body, kết quả mong đợi với Administrator)."""
    doc, batch = w["doc_req_a"], w["batch_a1"]
    detail = api.get(f"/documents/{doc}/review", headers=bearer("rev-a")).json()
    d, b, scope = f"/documents/{doc}", f"/batches/{batch}", f"/clients/{w['client']['A']}/engagements/E1"
    picked = {"document_ids": [doc], "reason": " "}
    ok, reason, forbidden = (200, None), (422, "reason_required"), (403, "forbidden")
    return {
        ("GET", "/review-queues/{queue}"): (f"/review-queues/READY_FOR_REVIEW?batch_id={batch}", None, ok),
        ("GET", "/batches/{batch_id}/review-status"): (f"{b}/review-status", None, ok),
        ("GET", "/clients/{client_id}/engagements/{engagement_id}/review-status"): (f"{scope}/review-status", None, ok),
        ("GET", "/documents/{document_id}/review"): (f"{d}/review", None, ok),
        ("GET", "/batches/{batch_id}/approval-summary"): (f"{b}/approval-summary", None, ok),
        ("GET", "/batches/{batch_id}/approvals"): (f"{b}/approvals", None, ok),
        ("GET", "/approvals/pending"): (f"/approvals/pending?client_id={w['client']['A']}", None, ok),
        ("GET", "/documents/{document_id}/decision"): (f"{d}/decision", None, ok),
        # Việc của Reviewer / Engagement Manager: được làm nhưng phải có lý do
        ("PATCH", "/documents/{document_id}/fields/{field_id}"): (
            f"{d}/fields/{detail['fields'][0]['id']}", {"value": "9", "reason": " "}, reason),
        ("POST", "/documents/{document_id}/ready-for-review"): (f"{d}/ready-for-review", {"reason": " "}, reason),
        ("POST", "/documents/{document_id}/submit-review"): (
            f"{d}/submit-review", {"outcome": "WAITING_MANAGER_APPROVAL"}, reason),
        ("POST", "/documents/{document_id}/reprocess"): (f"{d}/reprocess", None, reason),
        ("POST", "/batches/{batch_id}/approve"): (f"{b}/approve", {"document_ids": [doc]}, reason),
        ("POST", "/batches/{batch_id}/return"): (f"{b}/return", {**picked, "to": "reviewer"}, reason),
        ("POST", "/batches/{batch_id}/reject"): (f"{b}/reject", picked, reason),
        # Admin has global permissions; workflow still rejects invalid state/ownership.
        ("POST", "/batches/{batch_id}/documents/{document_id}/triage"): (
            f"{b}/documents/{doc}/triage", {"decision": "ACCEPT"}, (409, "review_not_allowed")),
        ("POST", "/batches/{batch_id}/documents/{document_id}/triage/restore"): (
            f"{b}/documents/{doc}/triage/restore", None, (409, "review_not_allowed")),
        ("POST", "/batches/{batch_id}/documents/submit"): (
            f"{b}/documents/submit", {"document_ids": [doc]}, ok),
        ("POST", "/documents/{document_id}/resubmit"): (f"{d}/resubmit", {"note": "x"}, (409, "resubmit_not_allowed")),
    }


def _interventions(*entity_ids: str) -> list[AuditLog]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.entity_id.in_(entity_ids),
                                                      AuditLog.action == "admin_intervention")
                               .order_by(AuditLog.created_at)))


def test_administrator_needs_a_reason_for_reviewer_and_manager_work(api, world):
    calls, admin = _admin_calls(api, world), bearer("admin-1")
    routes = {(method, route.path) for router in (review_api.router, approval_api.router)
              for route in router.routes for method in route.methods}
    assert routes == set(calls)  # API mới của hai module phải được thêm vào đây

    for (method, path), (url, body, expected) in calls.items():
        r = api.request(method, url, json=body, headers=admin)
        code = None if r.status_code == 200 else r.json()["error_code"]
        assert (r.status_code, code) == expected, (method, path, r.text)
        if path == "/batches/{batch_id}/documents/submit":
            assert r.json()["results"][0]["reason"] == "review_not_allowed"
    # Thiếu lý do thì không có gì thay đổi.
    assert _doc(world["doc_req_a"]).review_status == "WAITING_MANAGER_APPROVAL"
    assert _interventions(world["doc_req_a"], world["batch_a1"]) == []
    with SessionLocal() as db:
        assert db.scalars(select(ReviewChange).where(ReviewChange.actor == "admin-1")).all() == []
    missing = f"/clients/{world['client']['A']}/engagements/khong-co/review-status"
    assert api.get(missing, headers=admin).status_code == 404


def test_administrator_fixes_a_document_but_cannot_approve_it(api, world):
    doc, batch, admin = world["doc_req_a"], world["batch_a1"], bearer("admin-1")
    api.post(f"/batches/{batch}/return", json={"document_ids": [doc], "to": "reviewer", "reason": "Sai tên"},
             headers=bearer("mgr-a"))
    field = next(f for f in api.get(f"/documents/{doc}/review", headers=admin).json()["fields"]
                 if f["field_name"] == "buyer_name")
    steps = [
        ("PATCH", f"/documents/{doc}/fields/{field['id']}", {"value": "CÔNG TY A", "reason": "Reviewer nghỉ đột xuất"}),
        ("POST", f"/documents/{doc}/ready-for-review", {"reason": "Đã đối chiếu"}),
        ("POST", f"/documents/{doc}/submit-review", {"outcome": "WAITING_MANAGER_APPROVAL", "note": "Gửi thay"}),
    ]
    for method, url, body in steps:
        r = api.request(method, url, json=body, headers=admin)
        assert r.status_code == 200, r.text

    events = _interventions(doc)
    assert [(e.after_data["action"], e.after_data["reason"]) for e in events] == [
        ("field_corrected", "Reviewer nghỉ đột xuất"), ("review_marked_ready", "Đã đối chiếu"),
        ("review_submitted", "Gửi thay")]
    assert all(e.actor == "admin-1" and e.after_data["permission"] == "document.review" for e in events)
    assert events[0].correlation_id == _audits(doc, "field_corrected")[-1].correlation_id

    approve = {"document_ids": [doc], "note": "Cần gấp"}
    denied = api.post(f"/batches/{batch}/approve", json=approve, headers=admin)
    assert (denied.status_code, denied.json()["error_code"]) == (409, "nothing_to_approve")
    assert denied.json()["details"]["excluded"] == [{"document_id": doc, "reason": "self_reviewed"}]
    assert api.post(f"/batches/{batch}/approve", json=approve, headers=bearer("mgr-a")).status_code == 200


def test_administrator_decides_for_an_absent_manager(api, world):
    batch, admin = world["batch_a1"], bearer("admin-1")
    approved = api.post(f"/batches/{batch}/approve", headers=admin,
                        json={"document_ids": [world["doc_req_a"]], "note": "Manager vắng"})
    assert approved.status_code == 200, approved.text
    rejected = api.post(f"/batches/{batch}/reject", headers=admin,
                        json={"document_ids": [world["doc_ok2"]], "reason": "Sai kỳ kê khai"})
    assert rejected.status_code == 200, rejected.text
    assert (_doc(world["doc_req_a"]).review_status, _doc(world["doc_ok2"]).review_status) == (
        "APPROVED", "NEEDS_RESUBMISSION")
    assert [(e.after_data["action"], e.after_data["reason"], e.correlation_id) for e in _interventions(batch)] == [
        ("batch_approved", "Manager vắng", approved.json()["correlation_id"]),
        ("batch_rejected", "Sai kỳ kê khai", rejected.json()["correlation_id"])]


def test_administrator_with_the_role_works_as_that_role(api, world):
    with SessionLocal() as db:
        db.add(UserEngagementRole(user_id="admin-1", client_id=world["client"]["A"], engagement_id="E1",
                                  role="engagement_manager", granted_by="test-setup"))
        db.commit()
    r = api.post(f"/batches/{world['batch_a1']}/approve", json={"document_ids": [world["doc_req_a"]]},
                 headers=bearer("admin-1"))
    assert r.status_code == 200, r.text
    assert _interventions(world["batch_a1"]) == []
