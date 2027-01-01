"""G4T-105: EM Approve / Reject, trả kết quả và lý do về Requester, Requester xử lý lại có kiểm soát.

Dữ liệu: dataset chính thức G4T-42 qua tests/authz_world.py. doc_req_a (req-a) và doc_ok2 (req-a2) là hai hóa
đơn sạch đã được Reviewer gửi Manager.
"""
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.domain_models import ApprovalRecord, AuditLog, BatchApproval
from app.models import Document
from tests.authz_world import bearer, clean_copy, upload
from tests.test_approval import _drain, world  # noqa: F401  (fixture dùng chung với G4T-33)


def _doc(document_id: str) -> Document:
    with SessionLocal() as db:
        return db.get(Document, document_id)


def _err(r):
    return r.status_code, r.json().get("error_code")


def _reject(api, w, doc_id, user="mgr-a", reason="Thiếu chữ ký số người bán"):
    return api.post(f"/batches/{w['batch_a1']}/reject", json={"document_ids": [doc_id], "reason": reason},
                    headers=bearer(user))


def test_reject_requires_reason_and_em_role(api, world):
    w = world
    assert api.post(f"/batches/{w['batch_a1']}/reject", json={"document_ids": [w["doc_req_a"]]},
                    headers=bearer("mgr-a")).status_code == 422
    assert _err(_reject(api, w, w["doc_req_a"], reason="   ")) == (422, "reason_required")
    for user, expected in (("rev-a", 403), ("req-a", 403), ("mgr-a-e2", 404), ("mgr-b", 404)):
        assert _reject(api, w, w["doc_req_a"], user=user).status_code == expected, user
    assert _doc(w["doc_req_a"]).review_status == "WAITING_MANAGER_APPROVAL"


def test_reject_returns_result_and_reason_to_requester(api, world):
    w = world
    doc_id = w["doc_req_a"]
    r = _reject(api, w, doc_id)
    assert r.status_code == 200, r.text
    assert (r.json()["decision"], r.json()["returned_to"]) == ("rejected", "requester")
    doc = _doc(doc_id)
    assert (doc.review_status, doc.review_queue) == ("NEEDS_RESUBMISSION", None)
    with SessionLocal() as db:
        rec = db.scalars(select(ApprovalRecord).where(ApprovalRecord.document_id == doc_id)).one()
        assert (rec.decision, rec.reason, rec.actor) == ("rejected", "Thiếu chữ ký số người bán", "mgr-a")
        assert rec.decided_at is not None
        assert db.scalars(select(BatchApproval.decision).where(BatchApproval.batch_id == w["batch_a1"])).all() == ["rejected"]
        audits = db.scalars(select(AuditLog).where(AuditLog.entity_id.in_([w["batch_a1"], doc_id]))
                            .where(AuditLog.action.in_(["batch_rejected", "review_status_changed"]))
                            .order_by(AuditLog.created_at)).all()
    batch_audit = [a for a in audits if a.action == "batch_rejected"][-1]
    assert (batch_audit.actor, batch_audit.after_data["decision"]) == ("mgr-a", "rejected")
    change = [a for a in audits if a.action == "review_status_changed" and a.entity_id == doc_id][-1]
    assert change.after_data["before"]["review_status"] == "WAITING_MANAGER_APPROVAL"
    assert change.after_data["after"]["review_status"] == "NEEDS_RESUBMISSION"
    assert change.correlation_id == batch_audit.correlation_id

    # Requester thấy kết quả và lý do trên chính hồ sơ của mình
    view = api.get(f"/documents/{doc_id}/decision", headers=bearer("req-a")).json()
    assert view["latest_decision"]["decision"] == "rejected"
    assert view["return_note"] == {"source": "manager", "reason": "Thiếu chữ ký số người bán", "actor": "mgr-a",
                                   "created_at": view["return_note"]["created_at"]}
    assert (view["can_resubmit"], view["can_replace"]) == (True, True)
    queue = api.get("/review-queues/NEEDS_RESUBMISSION", headers=bearer("req-a")).json()
    assert [i["document_id"] for i in queue["items"]] == [doc_id]
    # Requester khác cùng engagement không thấy hồ sơ này
    assert api.get(f"/documents/{doc_id}/decision", headers=bearer("req-a2")).status_code == 404
    # EM thấy nhưng không gửi lại thay Requester được
    assert api.get(f"/documents/{doc_id}/decision", headers=bearer("mgr-a")).json()["can_resubmit"] is False
    # Hồ sơ bị Reject không export được
    exp = api.post("/exports", json={"batch_id": w["batch_a1"], "document_ids": [doc_id]}, headers=bearer("mgr-a"))
    assert _err(exp) == (409, "export_not_allowed")


def test_resubmit_goes_back_through_reviewer_then_em(api, world):
    w = world
    doc_id = w["doc_req_a"]
    assert _reject(api, w, doc_id).status_code == 200
    assert api.post(f"/documents/{doc_id}/resubmit", json={"note": ""}, headers=bearer("req-a")).status_code == 422
    assert _err(api.post(f"/documents/{doc_id}/resubmit", json={"note": "x"}, headers=bearer("mgr-a"))) == (
        403, "forbidden")
    assert api.post(f"/documents/{doc_id}/resubmit", json={"note": "x"}, headers=bearer("req-a2")).status_code == 404

    r = api.post(f"/documents/{doc_id}/resubmit", headers=bearer("req-a"),
                 json={"note": "Đã liên hệ người bán, chữ ký số hợp lệ theo bản gốc"})
    assert r.status_code == 200, r.text
    assert (r.json()["review_status"], r.json()["review_queue"]) == ("IN_REVIEW", "NEEDS_CORRECTION")
    assert r.json()["can_resubmit"] is False
    # Không gửi lại lần hai khi chưa bị trả lại
    assert _err(api.post(f"/documents/{doc_id}/resubmit", json={"note": "x"}, headers=bearer("req-a"))) == (
        409, "resubmit_not_allowed")
    # Không đi thẳng tới EM: EM chưa duyệt được
    assert _err(api.post(f"/batches/{w['batch_a1']}/approve", json={"document_ids": [doc_id]},
                         headers=bearer("mgr-a"))) == (409, "nothing_to_approve")
    notes = [c for c in api.get(f"/documents/{doc_id}/review", headers=bearer("rev-a")).json()["changes"]
             if c["field_name"] == "__requester_note__"]
    assert notes[-1]["reason"].startswith("Đã liên hệ người bán") and notes[-1]["actor"] == "req-a"

    # Reviewer kiểm tra lại rồi gửi EM; EM duyệt; Requester thấy kết quả cuối
    assert api.post(f"/documents/{doc_id}/ready-for-review", json={"reason": "Đã đối chiếu bản gốc"},
                    headers=bearer("rev-a")).status_code == 200
    assert api.post(f"/documents/{doc_id}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                    headers=bearer("rev-a")).status_code == 200
    approve = api.post(f"/batches/{w['batch_a1']}/approve", json={"document_ids": [doc_id]}, headers=bearer("mgr-a"))
    assert approve.status_code == 200 and approve.json()["document_ids"] == [doc_id]
    view = api.get(f"/documents/{doc_id}/decision", headers=bearer("req-a")).json()
    assert [d["decision"] for d in view["decisions"]] == ["rejected", "approved"]
    assert view["review_status"] == "APPROVED" and view["return_note"] is None
    exp = api.post("/exports", json={"batch_id": w["batch_a1"], "document_ids": [doc_id]}, headers=bearer("mgr-a"))
    assert exp.status_code == 201, exp.text
    with SessionLocal() as db:
        resub = db.scalars(select(AuditLog).where(AuditLog.entity_id == doc_id,
                                                  AuditLog.action == "document_resubmitted")).all()
    seen = [(a.actor, a.after_data.get("mode"), a.after_data["outcome"]) for a in resub]
    assert ("mgr-a", None, "denied") in seen          # EM thử gửi lại thay Requester: bị chặn, có audit
    assert ("req-a", "resubmit", "success") in seen


def test_replace_with_corrected_file(api, world):
    w = world
    doc_id = w["doc_req_a"]
    assert _reject(api, w, doc_id).status_code == 200
    r = upload(api, "req-a", w["batch_a1"], "hd_0000047.xml", clean_copy("0000047"))
    assert r.status_code == 201, r.text
    new_id = r.json()["document_id"]
    _drain()
    # Hồ sơ thay thế phải của chính Requester, khác hồ sơ cũ
    for bad in (doc_id, w["doc_ok2"], "khong-ton-tai"):
        res = api.post(f"/documents/{doc_id}/resubmit", json={"note": "x", "replacement_document_id": bad},
                       headers=bearer("req-a"))
        assert _err(res) == (409, "invalid_replacement"), bad
    r = api.post(f"/documents/{doc_id}/resubmit", headers=bearer("req-a"),
                 json={"note": "Gửi bản hóa đơn đã điều chỉnh", "replacement_document_id": new_id})
    assert r.status_code == 200, r.text
    assert (r.json()["review_status"], r.json()["superseded_by"]) == ("SUPERSEDED", new_id)
    # Hồ sơ cũ khóa: không triage / duyệt / export; Manager thấy nó ở danh sách ngoại lệ
    assert _err(api.post(f"/batches/{w['batch_a1']}/documents/{doc_id}/triage", json={"decision": "ACCEPT"},
                         headers=bearer("req-a"))) == (409, "review_not_allowed")
    summary = api.get(f"/batches/{w['batch_a1']}/approval-summary", headers=bearer("mgr-a")).json()
    assert (doc_id, "superseded") in [(e["document_id"], e["reason"]) for e in summary["exceptions"]]
    # Hồ sơ mới đi luồng tiếp nhận bình thường
    assert api.post(f"/batches/{w['batch_a1']}/documents/{new_id}/triage", json={"decision": "ACCEPT"},
                    headers=bearer("req-a")).status_code == 200
    assert _doc(new_id).review_queue == "READY_FOR_REVIEW"


def test_requester_own_resubmission_triage_must_replace(api, world):
    """Requester tự chọn NEEDS_RESUBMISSION lúc tiếp nhận: không gửi lại chính file cũ, chỉ thay bằng file mới."""
    w = world
    r = upload(api, "req-a", w["batch_a1"], "hd_0000048.xml", clean_copy("0000048"))
    old = r.json()["document_id"]
    _drain()
    assert api.post(f"/batches/{w['batch_a1']}/documents/{old}/triage", headers=bearer("req-a"),
                    json={"decision": "NEEDS_RESUBMISSION", "reason": "Ảnh mờ"}).status_code == 200
    view = api.get(f"/documents/{old}/decision", headers=bearer("req-a")).json()
    assert (view["can_resubmit"], view["can_replace"]) == (False, True)
    assert _err(api.post(f"/documents/{old}/resubmit", json={"note": "x"}, headers=bearer("req-a"))) == (
        409, "resubmit_not_allowed")


def test_pending_list_only_in_engagements_em_approves(api, world):
    w = world
    mine = api.get("/approvals/pending", headers=bearer("mgr-a")).json()
    assert mine["total"] == 2
    assert {i["document_id"] for i in mine["items"]} == {w["doc_req_a"], w["doc_ok2"]}
    assert all(i["reviewed_by"] == ["rev-a"] and i["engagement_id"] == "E1" for i in mine["items"])
    for user in ("mgr-a-e2", "mgr-b", "rev-a", "req-a"):
        assert api.get("/approvals/pending", headers=bearer(user)).json()["total"] == 0, user
    assert api.get("/approvals/pending", headers=bearer("admin-1")).json()["total"] >= 2
    assert api.get("/approvals/pending", params={"client_id": w["client"]["B"]},
                   headers=bearer("mgr-a")).json()["total"] == 0
