"""G4T-98: triage, định tuyến 3 queue, sửa trường, lưu nháp / gửi review, tổng hợp, phân quyền và audit.

Dữ liệu dựng bằng API thật và token thật (tests/authz_world.py): khách hàng A (E1, E2), khách hàng B (E1).
"""
import re
import uuid

import pytest
from sqlalchemy import func, select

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
    assert _doc(world["doc_req_a"]).review_queue == "READY_FOR_REVIEW"
    assert _doc(world["doc_dlq"]).review_queue == "PROCESSING_ERROR"
    bad = _doc(world["doc_bad"])
    assert bad.review_queue == "NEEDS_CORRECTION" and bad.review_status is None
    # mỗi lần đổi queue có audit, kèm correlation_id của job
    events = _audits(world["doc_bad"], "review_queue_changed")
    assert events and events[-1].after_data["after"]["review_queue"] == "NEEDS_CORRECTION"
    assert events[-1].after_data["reason"] == "validation_blocking"
    assert events[-1].correlation_id


def test_review_detail_reads_g4t29_g4t30_results(api, world):
    body = api.get(f"/documents/{world['doc_bad']}/review", headers=bearer("rev-a")).json()
    assert "totals_consistent" in body["blocking"]
    assert body["document_verdict"] == "failed" and body["can_submit_to_manager"] is False
    assert {v["scope"] for v in body["validations"]} == {"field", "whole_document"}
    gross = next(f for f in body["fields"] if f["field_name"] == "gross_total")
    assert gross["raw_value"] == "49600000" and gross["corrected_value"] is None


def test_pdf_not_checked_never_ready_for_review(api, world, monkeypatch):
    from tests.authz_world import FIXTURES, GROUND_TRUTH
    monkeypatch.setenv("OCR_ENABLED", "0")
    name = "invoice_digital_text_layer.pdf"
    r = upload(api, "req-a", world["batch_a1"], name, (FIXTURES / GROUND_TRUTH[name]["relative_path"]).read_bytes())
    doc_id = r.json()["document_id"]
    while process_one(SessionLocal, main.store, worker_id="w-review"):
        pass
    assert _doc(doc_id).review_queue == "NEEDS_CORRECTION"


# ---------------------------------------------------------------- triage

def test_requester_triages_own_document_and_routing_follows(api, world):
    url = f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage"
    r = api.post(url, json={"decision": "DUPLICATE", "reason": "Trùng với file gửi hôm qua"}, headers=bearer("req-a"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["triage_decision"], body["triage_by"], body["review_queue"]) == ("DUPLICATE", "req-a", None)
    assert _audits(world["doc_req_a"], "document_triaged")[-1].after_data["after"] == "DUPLICATE"

    r = api.post(url, json={"decision": "ACCEPT"}, headers=bearer("req-a"))
    assert r.json()["review_queue"] == "READY_FOR_REVIEW" and r.json()["triage_reason"] is None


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
    ("admin-1", 404),    # administrator không mặc nhiên xem chứng từ
    ("rev-a", 403),      # thấy hồ sơ nhưng reviewer không triage
])
def test_triage_scope_and_role(api, world, user, status):
    r = api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a']}/triage",
                 json={"decision": "ACCEPT"}, headers=bearer(user))
    assert r.status_code == status
    denied = [a for a in _audits(world["doc_req_a"], "document_triaged") if a.after_data["outcome"] == "denied"]
    assert len(denied) == (1 if status == 403 else 0)
    assert _doc(world["doc_req_a"]).triage_decision is None


def test_manager_can_triage(api, world):
    r = api.post(f"/batches/{world['batch_a1']}/documents/{world['doc_req_a2']}/triage",
                 json={"decision": "IRRELEVANT", "reason": "Không phải chứng từ thuế"}, headers=bearer("mgr-a"))
    assert r.status_code == 200 and r.json()["review_queue"] is None


# ---------------------------------------------------------------- queue và tổng hợp

def test_queue_lists_are_scoped(api, world):
    ready = api.get("/review-queues/READY_FOR_REVIEW", headers=bearer("rev-a")).json()
    ids = {i["document_id"] for i in ready["items"]}
    assert world["doc_req_a"] in ids and world["doc_b"] not in ids
    # INVOICE_3 (thuế suất 0%, bán cho nước ngoài) có cảnh báo G4T-30 nên vào NEEDS_CORRECTION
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


def test_batch_and_engagement_status(api, world):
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


def test_batch_status_exposes_creator_only_to_allowed_users(api, world):
    url = f"/batches/{world['batch_a1']}/review-status"
    full = api.get(url, headers=bearer("rev-a")).json()
    assert full["created_at"] and full["created_by"]
    other = api.get(url, headers=bearer("req-a2")).json()
    assert other["created_at"]
    assert other["created_by"] in (None, "req-a2")  # requester không thấy tên người tạo khác
    if full["created_by"] != "req-a2":
        assert other["created_by"] is None


# ---------------------------------------------------------------- sửa trường, nháp, gửi review

def test_correction_keeps_original_and_revalidates(api, world):
    doc_id = world["doc_bad"]
    field_id = _field_id(api, "rev-a", doc_id, "gross_total")
    r = api.patch(f"/documents/{doc_id}/fields/{field_id}", json={"value": "49500000", "reason": "Đối chiếu bản gốc"},
                  headers=bearer("rev-a"))
    assert r.status_code == 200, r.text
    body = r.json()
    gross = next(f for f in body["fields"] if f["id"] == field_id)
    assert (gross["raw_value"], gross["corrected_value"], gross["effective_value"]) == ("49600000", "49500000",
                                                                                        "49500000")
    assert body["blocking"] == [] and body["review_queue"] == "READY_FOR_REVIEW"
    assert body["review_status"] == "IN_REVIEW" and body["can_submit_to_manager"] is True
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
    other_field = _field_id(api, "rev-a", world["doc_req_a"], "gross_total")
    r = api.patch(f"/documents/{world['doc_bad']}/fields/{other_field}", json={"value": "1", "reason": "x"},
                  headers=bearer("rev-a"))
    assert r.status_code == 404


def test_submit_blocked_until_blocking_validation_fixed(api, world):
    doc_id = world["doc_bad"]
    r = api.post(f"/documents/{doc_id}/submit-review", json={"outcome": "WAITING_MANAGER_APPROVAL"},
                 headers=bearer("rev-a"))
    assert r.status_code == 409 and r.json()["error_code"] == "review_blocked"
    assert r.headers.get("X-Correlation-ID")
    assert _audits(doc_id, "review_submitted")[-1].after_data["outcome"] == "conflict"

    field_id = _field_id(api, "rev-a", doc_id, "gross_total")
    api.patch(f"/documents/{doc_id}/fields/{field_id}", json={"value": "49500000", "reason": "Theo bản gốc"},
              headers=bearer("rev-a"))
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
    assert api.get(f"/documents/{world['doc_req_a']}/original", headers=bearer("admin-1")).status_code == 404
    assert api.get(f"/documents/{uuid.uuid4()}/original", headers=bearer("rev-a")).status_code == 404

# ---------------------------------------------------------------- ownership gate: reject before persisting extracted content

def _replace_invoice_tax_ids(data: bytes, replacements: list[bytes]) -> bytes:
    matches = list(re.finditer(rb"<MST>.*?</MST>", data, flags=re.DOTALL))
    assert len(matches) >= len(replacements), "fixture must contain seller and buyer MST"
    for match, value in reversed(list(zip(matches, replacements))):
        data = data[:match.start()] + b"<MST>" + value + b"</MST>" + data[match.end():]
    return data


def _run_worker_until_idle():
    while process_one(SessionLocal, main.store, worker_id="w-mst-gate"):
        pass


def test_foreign_invoice_is_rejected_without_persisting_extraction(api, world):
    foreign = _replace_invoice_tax_ids(invoice(INVOICE_1), [b"9999999999", b"8888888888"])
    response = upload(api, "req-a", world["batch_a1"], "foreign-company.xml", foreign)
    assert response.status_code == 201, response.text
    document_id = response.json()["document_id"]
    submission_id = response.json()["submission_id"]

    _run_worker_until_idle()

    doc = _doc(document_id)
    assert doc.status == "rejected"
    assert doc.review_queue is None
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ExtractionRun)
                         .where(ExtractionRun.document_id == document_id)) == 0

    assert api.get(f"/documents/{document_id}", headers=bearer("req-a")).status_code == 404
    assert api.get(f"/documents/{document_id}/extraction", headers=bearer("req-a")).status_code == 404
    assert api.get(f"/documents/{document_id}/original", headers=bearer("req-a")).status_code == 404
    queue = api.get("/review-queues/READY_FOR_REVIEW", headers=bearer("rev-a")).json()
    assert document_id not in {item["document_id"] for item in queue["items"]}

    history = api.get("/submissions", headers=bearer("req-a")).json()["items"]
    receipt = next(item for item in history if item["submission_id"] == submission_id)
    assert receipt["document_id"] is None
    assert receipt["file_name"] == "Tài liệu không được tiếp nhận"
    assert receipt["size"] == 0 and receipt["sha256"] is None

    manifest = api.get(f"/batches/{world['batch_a1']}/manifest", headers=bearer("req-a")).json()
    manifest_item = next(item for item in manifest["items"] if item["submission_id"] == submission_id)
    assert manifest_item["document_id"] is None
    assert manifest_item["file_name"] == "Tài liệu không được tiếp nhận"
    assert manifest_item["size"] == 0 and manifest_item["sha256"] is None


def test_unverified_invoice_is_quarantined_without_persisting_extraction(api, world):
    ambiguous = _replace_invoice_tax_ids(invoice(INVOICE_1), [b"9999999999", b""])
    response = upload(api, "req-a", world["batch_a1"], "unverified-company.xml", ambiguous)
    assert response.status_code == 201, response.text
    document_id = response.json()["document_id"]

    _run_worker_until_idle()

    doc = _doc(document_id)
    assert doc.status == "quarantined"
    assert doc.review_queue is None
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(ExtractionRun)
                         .where(ExtractionRun.document_id == document_id)) == 0
    assert api.get(f"/documents/{document_id}/review", headers=bearer("rev-a")).status_code == 404
    assert api.get(f"/documents/{document_id}/original", headers=bearer("rev-a")).status_code == 404


def test_requester_can_list_tax_entities_only_inside_assigned_client(api, world):
    own = api.get(f"/clients/{world['client']['A']}/entities", headers=bearer("req-a"))
    foreign = api.get(f"/clients/{world['client']['B']}/entities", headers=bearer("req-a"))
    assert own.status_code == 200, own.text
    assert len(own.json()) >= 1
    assert foreign.status_code == 404


# ---------------------------------------------------------------- Done queue / bulk Reviewer actions

def test_reviewer_can_mark_done_and_reopen_documents(api, world):
    document_id = world["doc_req_a"]
    done = api.post("/review-documents/bulk-state",
                    json={"document_ids": [document_id], "action": "DONE"},
                    headers=bearer("rev-a"))
    assert done.status_code == 200, done.text
    assert done.json()["updated"] == 1
    doc = _doc(document_id)
    assert doc.review_status == "DONE" and doc.review_queue is None

    listed = api.get("/review-queues/DONE", headers=bearer("rev-a"))
    assert listed.status_code == 200, listed.text
    assert document_id in {item["document_id"] for item in listed.json()["items"]}

    reopened = api.post("/review-documents/bulk-state",
                        json={"document_ids": [document_id], "action": "REOPEN"},
                        headers=bearer("rev-a"))
    assert reopened.status_code == 200, reopened.text
    doc = _doc(document_id)
    assert doc.review_status is None and doc.review_queue == "READY_FOR_REVIEW"


def test_bulk_done_is_atomic_when_one_document_is_not_eligible(api, world):
    good_id = world["doc_req_a"]
    bad_id = world["doc_dlq"]
    response = api.post("/review-documents/bulk-state",
                        json={"document_ids": [good_id, bad_id], "action": "DONE"},
                        headers=bearer("rev-a"))
    assert response.status_code in (400, 403, 409, 422), response.text
    assert _doc(good_id).review_status is None
