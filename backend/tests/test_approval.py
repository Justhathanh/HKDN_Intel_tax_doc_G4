"""G4T-33: Manager duyệt cả lô / một phần, trả hồ sơ có lý do, chặn tự duyệt, RBAC và audit."""
import uuid

import pytest
from sqlalchemy import select

from app import main
from app.db import SessionLocal
from app.domain_models import ApprovalRecord, AuditLog, BatchApproval
from app.models import Document, Submission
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
