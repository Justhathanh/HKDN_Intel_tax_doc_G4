"""G4T-98: triage, định tuyến 3 queue, sửa trường, lưu nháp / gửi review, tổng hợp, phân quyền và audit.

Dữ liệu dựng bằng API thật và token thật (tests/authz_world.py): khách hàng A (E1, E2), khách hàng B (E1).
"""
import uuid

import pytest
from sqlalchemy import select

from app import main
from app.db import SessionLocal
from app.domain_models import AuditLog, ExtractedField, ExtractionRun, ReviewCase, ReviewChange
from app.models import Document
from app.worker import process_one
from tests.authz_world import INVOICE_1, bearer, build_world, invoice, upload

# Hóa đơn chuẩn nhưng tổng thanh toán lệch 100.000 đồng: G4T-30 chặn ở quy tắc totals_consistent.
BAD_TOTAL = (b"<TgTTTBSo>49500000", b"<TgTTTBSo>49600000")


@pytest.fixture()
def world(api):
    w = build_world(api)
    data = invoice(INVOICE_1).replace(*BAD_TOTAL)
    r = upload(api, "req-a", w["batch_a1"], "lech_tong.xml", data)
    assert r.status_code == 201, r.text
    w["doc_bad"] = r.json()["document_id"]
    while process_one(SessionLocal, main.store, worker_id="w-review"):
        pass
    return w


def _doc(document_id: str) -> Document:
    with SessionLocal() as db:
        return db.get(Document, document_id)


def _audits(document_id: str, action: str) -> list[AuditLog]:
    with SessionLocal() as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.entity_id == document_id, AuditLog.action == action)
                               .order_by(AuditLog.created_at)))


def _field_id(api, user: str, document_id: str, name: str) -> str:
    body = api.get(f"/documents/{document_id}/review", headers=bearer(user)).json()
    return next(f["id"] for f in body["fields"] if f["field_name"] == name)


# ---------------------------------------------------------------- định tuyến sau xử lý

def test_worker_routes_documents_into_three_queues(world):
    # Extraction runs automatically, but Reviewer must not see it until Requester decides.
    assert _doc(world["doc_req_a"]).review_queue is None
    assert _doc(world["doc_dlq"]).review_queue == "PROCESSING_ERROR"
    bad = _doc(world["doc_bad"])
    assert bad.review_queue is None and bad.review_status is None
    # Chưa có quyết định Requester thì không đưa vào hàng Reviewer, dù Validation có lỗi.
    assert _audits(world["doc_bad"], "review_queue_changed") == []
    # Lỗi kỹ thuật cuối cùng vẫn vào PROCESSING_ERROR và có audit.
    events = _audits(world["doc_dlq"], "review_queue_changed")
    assert events and events[-1].after_data["after"]["review_queue"] == "PROCESSING_ERROR"
    assert events[-1].after_data["reason"] == "job_dead_letter"
    assert events[-1].correlation_id


def test_review_detail_reads_g4t29_g4t30_results(api, world):
    body = api.get(f"/documents/{world['doc_bad']}/review", headers=bearer("rev-a")).json()
    assert "totals_consistent" in body["blocking"]
    assert body["document_verdict"] == "failed" and body["can_submit_to_manager"] is False
    assert {v["scope"] for v in body["validations"]} == {"field", "whole_document"}
    gross = next(f for f in body["fields"] if f["field_name"] == "gross_total")
    assert gross["raw_value"] == "49600000" and gross["corrected_value"] is None


def test_pdf_not_checked_waits_for_requester_then_enters_ready_queue(api, world, monkeypatch):
    from tests.authz_world import FIXTURES, GROUND_TRUTH
    monkeypatch.setenv("OCR_ENABLED", "0")
    name = "invoice_digital_text_layer.pdf"
    # The PDF fixture belongs to buyer MST 0317654321; create a matching tenant
    # instead of uploading it into Client A and correctly triggering ownership rejection.
    client_id = api.post("/clients", json={"name": "PDF validation client", "tax_id": "0317654321"},
                         headers=bearer("admin-1")).json()["id"]
    api.post("/admin/engagements", json={"client_id": client_id, "code": "PDF-E1"}, headers=bearer("admin-1"))
    api.post("/admin/engagement-roles", json={"user_id": "req-a", "client_id": client_id,
             "engagement_id": "PDF-E1", "role": "requester"}, headers=bearer("admin-1"))
    batch_id = api.post("/batches", json={"client_id": client_id, "engagement_id": "PDF-E1"},
                        headers=bearer("req-a")).json()["id"]
    r = upload(api, "req-a", batch_id, name, (FIXTURES / GROUND_TRUTH[name]["relative_path"]).read_bytes())
    doc_id = r.json()["document_id"]
    while process_one(SessionLocal, main.store, worker_id="w-review"):
        pass
    # Whole-document PDF checks are deferred in Sprint 4; this is not a failed
    # validation. Clean extraction can enter the Reviewer queue for source comparison.
    assert _doc(doc_id).review_queue is None
    accepted = api.post(f"/batches/{batch_id}/documents/{doc_id}/triage",
                        json={"decision": "ACCEPT"}, headers=bearer("req-a"))
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["review_queue"] == "READY_FOR_REVIEW"


# ---------------------------------------------------------------- triage

def test_requester_triages_own_document_once(api, world):
    url = f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage"
    r = api.post(url, json={"decision": "ACCEPT"}, headers=bearer("req-a"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["triage_decision"], body["triage_by"], body["review_queue"]) == ("ACCEPT", "req-a", "READY_FOR_REVIEW")
    assert body["triage_reason"] is None
    assert _audits(world["doc_req_a"], "document_triaged")[-1].after_data["after"] == "ACCEPT"

    repeated = api.post(url, json={"decision": "DUPLICATE", "reason": "Không được quyết định lần hai"},
                        headers=bearer("req-a"))
    assert repeated.status_code == 409


def test_batch_submit_documents_mixed_and_dedup(api, world):
    """Gửi hàng loạt (G4T-102): file đủ điều kiện được accepted, file lỗi bị rejected kèm reason, trùng ID bỏ qua."""
    batch_id = world["batch_a1"]
    ready_doc_id = world["doc_req_a"]
    blocked_doc_id = world["doc_bad"]

    resp = api.post(
        f"/batches/{batch_id}/documents/submit",
        headers=bearer("req-a"),
        json={
            "document_ids": [ready_doc_id, blocked_doc_id, ready_doc_id, "non-existent-id"],
            "reason": "Gửi Reviewer kiểm tra theo lô",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["batch_id"] == batch_id
    assert data["accepted_count"] == 1
    assert data["rejected_count"] == 2

    by_id = {item["document_id"]: item for item in data["results"]}
    assert by_id[ready_doc_id]["status"] == "accepted"
    assert _doc(ready_doc_id).triage_decision == "ACCEPT"
    assert _doc(ready_doc_id).review_queue == "READY_FOR_REVIEW"
    assert _audits(ready_doc_id, "document_triaged")[-1].after_data["via"] == "batch_submit"

    assert by_id[blocked_doc_id]["status"] == "rejected"
    assert by_id[blocked_doc_id]["reason"] == "validation_blocking_or_warning"
    assert _doc(blocked_doc_id).triage_decision is None

    assert by_id["non-existent-id"]["status"] == "rejected"
    assert by_id["non-existent-id"]["reason"] == "document_not_found_in_batch"


def test_batch_submit_documents_forbidden_without_triage_perm(api, world):
    """Người dùng không có quyền DOCUMENT_TRIAGE gọi batch submit phải bị chặn 403."""
    resp = api.post(
        f"/batches/{world['batch_a1']}/documents/submit",
        headers=bearer("rev-a"),
        json={"document_ids": [world["doc_req_a"]]},
    )
    assert resp.status_code == 403


def test_requester_cannot_decide_before_extraction_finishes(api, world):
    data = invoice(INVOICE_1) + b"\n<!-- pending requester decision -->\n"
    uploaded = upload(api, "req-a", world["batch_a1"], "pending_triage.xml", data)
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["document_id"]
    response = api.post(f"/batches/{world['batch_a1']}/documents/{document_id}/triage",
                        json={"decision": "ACCEPT"}, headers=bearer("req-a"))
    assert response.status_code == 409
    assert _doc(document_id).triage_decision is None
    assert _doc(document_id).review_queue is None


def test_reviewer_cannot_skip_requester_triage(api, world):
    document_id = world["doc_req_a"]
    ready = api.post(f"/documents/{document_id}/ready-for-review",
                     json={"reason": "Bỏ qua Requester"}, headers=bearer("rev-a"))
    assert ready.status_code == 409
    submit = api.post(f"/documents/{document_id}/submit-review",
                      json={"outcome": "WAITING_MANAGER_APPROVAL"}, headers=bearer("rev-a"))
    assert submit.status_code == 409
    field_id = _field_id(api, "rev-a", document_id, "gross_total")
    correction = api.patch(f"/documents/{document_id}/fields/{field_id}",
                           json={"value": "1", "reason": "Bỏ qua Requester"}, headers=bearer("rev-a"))
    assert correction.status_code == 409


def test_manager_can_reprocess_unknown_classification_without_overwriting_history(api, world):
    document_id = world["doc_req_a"]
    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == document_id)
                        .order_by(ExtractionRun.started_at.desc()).limit(1))
        assert run is not None
        run.metadata_json = {**(run.metadata_json or {}), "document_type": "unknown"}
        db.commit()
        old_run_id = run.id

    denied = api.post(f"/documents/{document_id}/reprocess", headers=bearer("req-a"))
    assert denied.status_code == 403

    response = api.post(f"/documents/{document_id}/reprocess", headers=bearer("mgr-a"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["document_id"] == document_id
    assert body["status"] == "queued" and body["created"] is True
    assert body["attempt_no"] == 2

    duplicate = api.post(f"/documents/{document_id}/reprocess", headers=bearer("mgr-a"))
    assert duplicate.status_code == 200
    assert duplicate.json()["job_id"] == body["job_id"]
    assert duplicate.json()["created"] is False

    with SessionLocal() as db:
        runs = list(db.scalars(select(ExtractionRun).where(ExtractionRun.document_id == document_id)))
        assert len(runs) == 1 and runs[0].id == old_run_id
    events = _audits(body["job_id"], "document_reprocess_requested")
    assert events


def test_requester_invalid_extraction_routes_to_reviewer_correction(api, world):
    url = f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage"
    response = api.post(url, json={"decision": "INVALID", "field_issues": [
        {"field_name": "gross_total", "reason": "Tổng thanh toán trích xuất sai"}]},
        headers=bearer("req-a"))
    assert response.status_code == 200, response.text
    assert response.json()["review_queue"] == "NEEDS_CORRECTION"
    assert "gross_total" in response.json()["triage_reason"]
    assert "Tổng thanh toán trích xuất sai" in response.json()["triage_reason"]
    queue = api.get("/review-queues/NEEDS_CORRECTION", headers=bearer("rev-a")).json()
    assert world["doc_req_a"] in {item["document_id"] for item in queue["items"]}


@pytest.mark.parametrize("user, status", [
    ("req-a", 403), ("mgr-a", 403), ("rev-a-e2", 404), ("mgr-b", 404),
])
def test_only_assigned_reviewer_can_mark_ready(api, world, user, status):
    response = api.post(f"/documents/{world['doc_req_a']}/ready-for-review",
                        json={"reason": "Đã đối chiếu bản gốc"}, headers=bearer(user))
    assert response.status_code == status


def test_triage_requires_reason_when_not_accepted(api, world):
    r = api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage",
                 json={"decision": "INVALID"}, headers=bearer("req-a"))
    assert r.status_code == 422


def test_needs_resubmission_goes_back_to_requester(api, world):
    api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage",
             json={"decision": "NEEDS_RESUBMISSION", "reason": "Ảnh mờ, gửi lại bản rõ"}, headers=bearer("req-a"))
    assert _doc(world["doc_req_a"]).review_status == "NEEDS_RESUBMISSION"
    items = api.get("/review-queues/NEEDS_RESUBMISSION", headers=bearer("req-a")).json()["items"]
    assert [i["document_id"] for i in items] == [world["doc_req_a"]]
    assert api.get("/review-queues/NEEDS_RESUBMISSION", headers=bearer("req-a2")).json()["total"] == 0


@pytest.mark.parametrize("user, status", [
    ("req-a2", 404),     # requester khác: không thấy file của req-a
    ("mgr-a-e2", 404),   # engagement khác
    ("mgr-b", 404),      # khách hàng khác
    ("admin-1", 200),    # administrator có quyền superuser toàn cục
    ("rev-a", 403),      # thấy hồ sơ nhưng reviewer không triage
])
def test_triage_scope_and_role(api, world, user, status):
    r = api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage",
                 json={"decision": "ACCEPT"}, headers=bearer(user))
    assert r.status_code == status
    denied = [a for a in _audits(world["doc_req_a"], "document_triaged") if a.after_data["outcome"] == "denied"]
    assert len(denied) == (1 if status == 403 else 0)
    if user != "admin-1":
        assert _doc(world["doc_req_a"]).triage_decision is None


def test_manager_cannot_triage(api, world):
    r = api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a2']}/triage",
                 json={"decision": "IRRELEVANT", "reason": "Không phải chứng từ thuế"}, headers=bearer("mgr-a"))
    assert r.status_code == 403
    assert _doc(world["doc_req_a2"]).triage_decision is None


# ---------------------------------------------------------------- queue và tổng hợp

def test_queue_lists_are_scoped(api, world):
    api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage",
             json={"decision": "ACCEPT"}, headers=bearer("req-a"))
    api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a2']}/triage",
             json={"decision": "INVALID", "field_issues": [
                 {"field_name": "gross_total", "reason": "Requester đánh dấu cần đối chiếu"}]},
             headers=bearer("req-a2"))
    ready = api.get("/review-queues/READY_FOR_REVIEW", headers=bearer("rev-a")).json()
    ids = {i["document_id"] for i in ready["items"]}
    assert world["doc_req_a"] in ids and world["doc_b"] not in ids
    fix = api.get("/review-queues/NEEDS_CORRECTION", headers=bearer("rev-a")).json()
    assert world["doc_req_a2"] in {i["document_id"] for i in fix["items"]}
    own = api.get("/review-queues/READY_FOR_REVIEW", headers=bearer("req-a")).json()
    assert {i["document_id"] for i in own["items"]} == {world["doc_req_a"]}
    assert api.get("/review-queues/READY_FOR_REVIEW", headers=bearer("rev-a-e2")).json()["total"] == 0
    errors = api.get("/review-queues/PROCESSING_ERROR", params={"batch_id": world["batch_a1"]},
                     headers=bearer("rev-a")).json()
    assert [i["document_id"] for i in errors["items"]] == [world["doc_dlq"]]
    for user in ("mgr-b", "user-no-role"):  # lọc theo lô / khách hàng của người khác -> 404
        assert api.get("/review-queues/READY_FOR_REVIEW", params={"batch_id": world["batch_a1"]},
                       headers=bearer(user)).status_code == 404
        assert api.get("/review-queues/READY_FOR_REVIEW", params={"client_id": world["client"]["A"]},
                       headers=bearer(user)).status_code == 404
    assert api.get("/review-queues/UNKNOWN", headers=bearer("rev-a")).status_code == 422


def test_queue_filters_run_on_server(api, world):
    """G4T-112: lọc theo loại chứng từ, trạng thái, người gửi, người xử lý, từ khóa; đếm và phân trang sau khi lọc."""
    batch, flag = world["batch_a1"], {"decision": "INVALID", "field_issues": [
        {"field_name": "gross_total", "reason": "Cần đối chiếu"}]}
    owners = {world["doc_req_a"]: "req-a", world["doc_bad"]: "req-a", world["doc_req_a2"]: "req-a2"}
    for doc_id, owner in owners.items():
        r = api.post(f"/batches/{batch}/documents/{doc_id}/triage", json=flag, headers=bearer(owner))
        assert r.status_code == 200, r.text
    field = _field_id(api, "rev-a", world["doc_req_a"], "buyer_name")
    r = api.patch(f"/documents/{world['doc_req_a']}/fields/{field}",
                  json={"value": "Đã đối chiếu", "reason": "Theo bản gốc"}, headers=bearer("rev-a"))
    assert r.status_code == 200, r.text
    with SessionLocal() as db:  # một hồ sơ khác loại để thử lọc theo loại chứng từ
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == world["doc_req_a2"]))
        run.metadata_json = {**run.metadata_json, "document_type": "fee_receipt"}
        db.commit()

    def queue(user="rev-a", status=200, **params):
        response = api.get("/review-queues/NEEDS_CORRECTION", params=params, headers=bearer(user))
        assert response.status_code == status, response.text
        return response.json()

    def ids(**params):
        body = queue(**params)
        assert body["total"] == len(body["items"])
        return {item["document_id"] for item in body["items"]}

    assert ids() == set(owners)
    assert ids(requester="req-a2") == {world["doc_req_a2"]}
    from datetime import datetime, timedelta, timezone
    with SessionLocal() as db:
        events = db.scalars(select(AuditLog).where(AuditLog.entity_id == world["doc_req_a"])).all()
        for event in events:
            data = event.after_data or {}
            before, after = data.get("before"), data.get("after")
            if (isinstance(after, dict) and isinstance(before, dict) and after.get("review_queue") == "NEEDS_CORRECTION"
                    and before.get("review_queue") != "NEEDS_CORRECTION"):
                event.created_at = datetime.now(timezone.utc) - timedelta(hours=3)
        db.commit()
    assert ids(min_wait_hours=1) == {world["doc_req_a"]}
    assert ids(min_wait_hours=4) == set()
    assert queue("req-a2", min_wait_hours=1)["total"] == 0
    assert queue(min_wait_hours=1)["items"][0]["queue_wait_seconds"] >= 3 * 3600
    queue(status=422, min_wait_hours=0)

    assert ids(document_type="fee_receipt") == {world["doc_req_a2"]}
    assert ids(assignee="rev-a") == ids(review_status="IN_REVIEW") == {world["doc_req_a"]}
    assert ids(unassigned=True) == ids(review_status="NONE") == {world["doc_bad"], world["doc_req_a2"]}
    assert ids(q="LECH_tong") == {world["doc_bad"]} and ids(q="100%") == set()
    assert ids(requester="req-a", unassigned=True) == {world["doc_bad"]}
    assert ids(batch_id=batch, client_id=world["client"]["A"], requester="khong-co") == set()
    queue(status=422, review_status="APPROVED")
    item = next(i for i in queue()["items"] if i["document_id"] == world["doc_req_a"])
    assert (item["submitted_by"], item["assigned_to"]) == (["req-a"], "rev-a")

    # Phân trang ổn định: mỗi trang một hồ sơ, không lặp, không sót.
    pages = [queue(limit=1, offset=n) for n in range(4)]
    assert [page["total"] for page in pages] == [3] * 4
    assert [i["document_id"] for page in pages for i in page["items"]] == [i["document_id"] for i in queue()["items"]]

    options = queue(include_options=True, requester="req-a2")["filter_options"]  # không bị bộ lọc đang chọn thu hẹp
    assert options["requesters"] == ["req-a", "req-a2"] and options["assignees"] == ["rev-a"]
    assert options["review_statuses"] == ["IN_REVIEW", "NONE"] and "fee_receipt" in options["document_types"]
    # Bộ lọc không mở rộng phạm vi: Requester chỉ thấy hồ sơ mình gửi, người ngoài engagement không thấy gì.
    assert queue("req-a", requester="req-a2")["total"] == 0
    own = queue("req-a2", include_options=True)["filter_options"]
    assert own["requesters"] == ["req-a2"] and own["assignees"] == []
    assert not any(queue("rev-a-e2", include_options=True)["filter_options"].values())
    assert queue()["filter_options"] is None


def test_batch_and_engagement_status(api, world):
    api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage",
             json={"decision": "ACCEPT"}, headers=bearer("req-a"))
    api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a2']}/triage",
             json={"decision": "INVALID", "field_issues": [
                 {"field_name": "gross_total", "reason": "Cần Reviewer kiểm tra"}]},
             headers=bearer("req-a2"))
    api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_bad']}/triage",
             json={"decision": "INVALID", "field_issues": [
                 {"field_name": "gross_total", "reason": "Tổng tiền sai"}]},
             headers=bearer("req-a"))
    body = api.get(f"/batches/{world['batch_a1']}/review-status", headers=bearer("rev-a")).json()
    assert body["total"] == 4
    assert body["by_queue"] == {"READY_FOR_REVIEW": 1, "NEEDS_CORRECTION": 2, "PROCESSING_ERROR": 1}
    mine = api.get(f"/batches/{world['batch_a1']}/review-status", headers=bearer("req-a2")).json()
    assert mine["total"] == 1
    client_a = world["client"]["A"]
    eng = api.get(f"/clients/{client_a}/engagements/E1/review-status", headers=bearer("mgr-a")).json()
    assert eng["total"] == 4 and [b["batch_id"] for b in eng["batches"]] == [world["batch_a1"]]
    assert api.get(f"/clients/{client_a}/engagements/E1/review-status", headers=bearer("mgr-b")).status_code == 404
    assert api.get(f"/batches/{world['batch_a1']}/review-status", headers=bearer("mgr-b")).status_code == 404


# ---------------------------------------------------------------- sửa trường, nháp, gửi review

def test_correction_keeps_original_and_revalidates(api, world):
    doc_id = world["doc_bad"]
    triage = api.post(f"/batches/{world['batch_a1']}/documents/{doc_id}/triage",
                      json={"decision": "INVALID", "field_issues": [
                          {"field_name": "gross_total", "reason": "Requester đánh dấu tổng tiền sai"}]},
                      headers=bearer("req-a"))
    assert triage.status_code == 200, triage.text
    field_id = _field_id(api, "rev-a", doc_id, "gross_total")
    r = api.patch(f"/documents/{doc_id}/fields/{field_id}", json={"value": "49500000", "reason": "Đối chiếu bản gốc"},
                  headers=bearer("rev-a"))
    assert r.status_code == 200, r.text
    body = r.json()
    gross = next(f for f in body["fields"] if f["id"] == field_id)
    assert (gross["raw_value"], gross["corrected_value"], gross["effective_value"]) == ("49600000", "49500000",
                                                                                        "49500000")
    assert body["blocking"] == [] and body["review_queue"] == "NEEDS_CORRECTION"
    assert body["review_status"] == "IN_REVIEW" and body["can_submit_to_manager"] is False
    ready = api.post(f"/documents/{doc_id}/ready-for-review", json={"reason": "Đã đối chiếu bản gốc"},
                     headers=bearer("rev-a"))
    assert ready.status_code == 200, ready.text
    assert ready.json()["review_queue"] == "READY_FOR_REVIEW"
    assert ready.json()["can_submit_to_manager"] is True
    assert {v["revision"] for v in body["validations"]} == {1}
    change = body["changes"][-1]
    assert (change["old_value"], change["new_value"], change["actor"]) == ("49600000", "49500000", "rev-a")

    with SessionLocal() as db:  # bản ghi trích xuất gốc không bị ghi đè
        field = db.get(ExtractedField, field_id)
        assert (field.raw_value, field.normalized_value) == ("49600000", "49600000")
    audit = _audits(doc_id, "field_corrected")[-1]
    assert audit.after_data["field_name"] == "gross_total" and "49500000" not in str(audit.after_data)

    # bản nháp lưu ở server: đăng nhập lại (token mới) vẫn thấy
    again = api.get(f"/documents/{doc_id}/review", headers=bearer("rev-a")).json()
    assert again["review_status"] == "IN_REVIEW" and len(again["changes"]) == 1


@pytest.mark.parametrize("user, status", [("req-a", 403), ("mgr-a", 403), ("rev-a-e2", 404), ("mgr-b", 404)])
def test_only_reviewer_corrects(api, world, user, status):
    doc_id = world["doc_bad"]
    field_id = _field_id(api, "rev-a", doc_id, "gross_total")
    r = api.patch(f"/documents/{doc_id}/fields/{field_id}", json={"value": "1", "reason": "x"}, headers=bearer(user))
    assert r.status_code == status
    with SessionLocal() as db:
        assert db.get(ExtractedField, field_id).corrected_value is None


def test_field_from_other_document_is_not_found(api, world):
    triage = api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_bad']}/triage",
                      json={"decision": "INVALID", "field_issues": [
                          {"field_name": "gross_total", "reason": "Tổng tiền sai"}]},
                      headers=bearer("req-a"))
    assert triage.status_code == 200, triage.text
    other_field = _field_id(api, "rev-a", world["doc_req_a"], "gross_total")
    r = api.patch(f"/documents/{world['doc_bad']}/fields/{other_field}", json={"value": "1", "reason": "x"},
                  headers=bearer("rev-a"))
    assert r.status_code == 404


def test_submit_blocked_until_blocking_validation_fixed(api, world):
    doc_id = world["doc_bad"]
    triage = api.post(f"/batches/{world['batch_a1']}/documents/{doc_id}/triage",
                      json={"decision": "INVALID", "field_issues": [
                          {"field_name": "gross_total", "reason": "Tổng thanh toán cần chỉnh"}]},
                      headers=bearer("req-a"))
    assert triage.status_code == 200, triage.text
    r = api.post(f"/documents/{doc_id}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                 headers=bearer("rev-a"))
    assert r.status_code == 409 and r.json()["error_code"] == "review_blocked"
    assert r.headers.get("X-Correlation-ID")
    assert _audits(doc_id, "review_submitted")[-1].after_data["outcome"] == "conflict"

    field_id = _field_id(api, "rev-a", doc_id, "gross_total")
    api.patch(f"/documents/{doc_id}/fields/{field_id}", json={"value": "49500000", "reason": "Theo bản gốc"},
              headers=bearer("rev-a"))
    assert api.post(f"/documents/{doc_id}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                    headers=bearer("rev-a")).status_code == 409
    ready = api.post(f"/documents/{doc_id}/ready-for-review", json={"reason": "Đã đối chiếu bản gốc"},
                     headers=bearer("rev-a"))
    assert ready.status_code == 200, ready.text
    r = api.post(f"/documents/{doc_id}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                 headers=bearer("rev-a"))
    assert r.status_code == 200, r.text
    assert (r.json()["review_status"], r.json()["review_queue"]) == ("WAITING_MANAGER_APPROVAL", None)
    with SessionLocal() as db:
        case = db.scalar(select(ReviewCase).where(ReviewCase.document_id == doc_id))
        assert case.status == "waiting_manager_approval" and case.closed_at is not None

    # đã gửi Manager: Reviewer không sửa tiếp, Requester không triage lại
    r = api.patch(f"/documents/{doc_id}/fields/{field_id}", json={"value": "1", "reason": "x"}, headers=bearer("rev-a"))
    assert r.status_code == 409 and r.json()["error_code"] == "review_not_allowed"
    r = api.post(f"/batches/{world['batch_a1']}/documents/{doc_id}/triage", json={"decision": "ACCEPT"},
                 headers=bearer("req-a"))
    assert r.status_code == 409


def test_submit_without_corrections_and_other_outcomes(api, world):
    accepted = api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage",
                        json={"decision": "ACCEPT"}, headers=bearer("req-a"))
    assert accepted.status_code == 200, accepted.text
    flagged = api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a2']}/triage",
                       json={"decision": "INVALID", "field_issues": [
                           {"field_name": "gross_total", "reason": "Cần kiểm tra trước khi gửi lại"}]},
                       headers=bearer("req-a2"))
    assert flagged.status_code == 200, flagged.text
    r = api.post(f"/documents/{world['doc_req_a']}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                 headers=bearer("rev-a"))
    assert r.status_code == 200
    r = api.post(f"/documents/{world['doc_req_a2']}/submit-review", json={"outcome": "NEEDS_RESUBMISSION"},
                 headers=bearer("rev-a"))
    assert r.status_code == 422  # trả hồ sơ phải có ghi chú
    r = api.post(f"/documents/{world['doc_req_a2']}/submit-review",
                 json={"outcome": "NEEDS_RESUBMISSION", "note": "Thiếu trang 2"}, headers=bearer("rev-a"))
    assert (r.json()["review_status"], r.json()["review_queue"]) == ("NEEDS_RESUBMISSION", None)
    with SessionLocal() as db:
        note = db.scalar(select(ReviewChange).where(ReviewChange.field_name == "__review_note__"))
        assert note.reason == "Thiếu trang 2"


def test_processing_error_cannot_go_to_manager(api, world):
    doc_id = world["doc_dlq"]
    r = api.post(f"/documents/{doc_id}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                 headers=bearer("rev-a"))
    assert r.status_code == 409
    r = api.post(f"/documents/{doc_id}/submit-review", json={"outcome": "PROCESSING_RETRY", "note": "Chạy lại job"},
                 headers=bearer("rev-a"))
    assert (r.json()["review_status"], r.json()["review_queue"]) == ("PROCESSING_RETRY", "PROCESSING_ERROR")


# ---------------------------------------------------------------- file gốc

def test_original_file_for_reviewer_only_in_scope(api, world):
    r = api.get(f"/documents/{world['doc_req_a']}/original", headers=bearer("rev-a"))
    assert r.status_code == 200 and r.content == invoice(INVOICE_1)
    assert r.headers["content-disposition"].startswith("attachment;")
    assert api.get(f"/documents/{world['doc_req_a']}/original", headers=bearer("req-a2")).status_code == 404
    assert api.get(f"/documents/{world['doc_req_a']}/original", headers=bearer("admin-1")).status_code == 200
    assert api.get(f"/documents/{uuid.uuid4()}/original", headers=bearer("rev-a")).status_code == 404


def test_g4t104_unified_verification_queue(api, world):
    valid = world["doc_req_a"]
    corrected = world["doc_bad"]
    batch = world["batch_a1"]
    headers = bearer("rev-a")

    def queue_ids():
        response = api.get(
            "/review-queues/READY_FOR_REVIEW",
            headers=headers
        )
        assert response.status_code == 200
        return {
            item["document_id"]
            for item in response.json()["items"]
        }

    for doc_id, decision in [
        (valid, "ACCEPT"),
        (corrected, "INVALID")
    ]:
        body = {"decision": decision}
        if decision == "INVALID":
            body["field_issues"] = [{
                "field_name": "gross_total",
                "reason": "Incorrect total"
            }]

        response = api.post(
            f"/batches/{batch}/documents/{doc_id}/triage",
            json=body,
            headers=bearer("req-a")
        )
        assert response.status_code == 200, response.text

    assert valid in queue_ids()
    assert corrected not in queue_ids()

    blocked = api.post(
        f"/documents/{corrected}/submit-review",
        json={"outcome": "WAITING_MANAGER_APPROVAL"},
        headers=headers
    )
    assert blocked.status_code == 409

    field_id = _field_id(
        api, "rev-a", corrected, "gross_total"
    )

    response = api.patch(
        f"/documents/{corrected}/fields/{field_id}",
        json={
            "value": "49500000",
            "reason": "Verified against original"
        },
        headers=headers
    )
    assert response.status_code == 200, response.text

    ready = api.post(
        f"/documents/{corrected}/ready-for-review",
        json={"reason": "Verified and corrected"},
        headers=headers
    )
    assert ready.status_code == 200, ready.text

    assert {valid, corrected}.issubset(queue_ids())

    for doc_id in [valid, corrected]:
        response = api.post(
            f"/documents/{doc_id}/submit-review",
            json={"outcome": "WAITING_MANAGER_APPROVAL"},
            headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.json()["review_status"] == (
            "WAITING_MANAGER_APPROVAL"
        )

        events = _audits(doc_id, "review_submitted")
        assert events
        assert events[-1].after_data["outcome"] == "success"
        assert events[-1].created_at is not None
        assert events[-1].correlation_id
        assert _doc(doc_id).review_status == "WAITING_MANAGER_APPROVAL"

    assert valid not in queue_ids()
    assert corrected not in queue_ids()
    


def test_ocr_needs_review_waits_for_requester_not_processing_error(monkeypatch):
    from types import SimpleNamespace
    from app import review, jobs
    monkeypatch.setattr(review, "latest_job", lambda *_: SimpleNamespace(status=jobs.JobStatus.SUCCEEDED))
    monkeypatch.setattr(review, "latest_run", lambda *_: SimpleNamespace(status="needs_review"))
    monkeypatch.setattr(review, "run_fields", lambda *_: [SimpleNamespace(field_name="tax_withheld")])
    document = SimpleNamespace(id="doc", triage_decision=None)
    assert review.compute_queue(None, document) == (None, "awaiting_requester_decision")
    document.triage_decision = review.INVALID
    assert review.compute_queue(None, document)[0] == review.NEEDS_CORRECTION
