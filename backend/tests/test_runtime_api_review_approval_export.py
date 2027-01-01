"""Runtime validation of reviewer, manager approval, and export API flows."""

from app import main
from app.db import SessionLocal
from app.worker import process_one
from tests.authz_world import bearer, build_world, clean_copy, upload


def test_reviewer_manager_approval_and_export_flow(api):
    world = build_world(api)
    created = upload(api, "req-a", world["batch_a1"], "hoa_don_duyet_kiem_thu.xml", clean_copy("0000790"))
    assert created.status_code == 201, created.text
    document_id = created.json()["document_id"]
    assert process_one(SessionLocal, main.store, worker_id="runtime-review-test")

    requester, reviewer, manager = (bearer("req-a"), bearer("rev-a"), bearer("mgr-a"))
    triage = api.post(f"/batches/{world['batch_a1']}/documents/{document_id}/triage",
                      json={"decision": "ACCEPT"}, headers=requester)
    assert triage.status_code == 200, triage.text

    review_response = api.get(f"/documents/{document_id}/review", headers=reviewer)
    assert review_response.status_code == 200, review_response.text
    field = next(item for item in review_response.json()["fields"] if item["field_name"] == "buyer_name")
    corrected = api.patch(f"/documents/{document_id}/fields/{field['id']}",
                          json={"value": field["effective_value"], "reason": "Đối chiếu hóa đơn gốc"},
                          headers=reviewer)
    assert corrected.status_code == 200, corrected.text

    ready = api.post(f"/documents/{document_id}/ready-for-review",
                     json={"reason": "Đã đối chiếu các trường dữ liệu"}, headers=reviewer)
    assert ready.status_code == 200, ready.text
    queue = api.get("/review-queues/READY_FOR_REVIEW", headers=reviewer)
    assert queue.status_code == 200
    submitted = api.post(f"/documents/{document_id}/submit-review",
                         json={"outcome": "WAITING_MANAGER_APPROVAL"}, headers=reviewer)
    assert submitted.status_code == 200, submitted.text

    summary = api.get(f"/batches/{world['batch_a1']}/approval-summary", headers=manager)
    assert summary.status_code == 200, summary.text
    returned = api.post(f"/batches/{world['batch_a1']}/return",
                        json={"document_ids": [document_id], "to": "reviewer",
                              "reason": "Vui lòng rà soát lại"}, headers=manager)
    assert returned.status_code == 200, returned.text

    ready_again = api.post(f"/documents/{document_id}/ready-for-review",
                           json={"reason": "Đã rà soát theo góp ý"}, headers=reviewer)
    assert ready_again.status_code == 200, ready_again.text
    submitted_again = api.post(f"/documents/{document_id}/submit-review",
                               json={"outcome": "WAITING_MANAGER_APPROVAL"}, headers=reviewer)
    assert submitted_again.status_code == 200, submitted_again.text

    approved = api.post(f"/batches/{world['batch_a1']}/approve",
                        json={"document_ids": [document_id], "note": "Dữ liệu đã xác nhận"},
                        headers=manager)
    assert approved.status_code == 200, approved.text
    assert document_id in approved.json()["document_ids"]
    assert api.get(f"/batches/{world['batch_a1']}/approvals", headers=reviewer).status_code == 200

    export = api.post("/exports", headers=requester,
                      json={"batch_id": world["batch_a1"], "document_ids": [document_id], "format": "json"})
    assert export.status_code == 201, export.text
    export_id = export.json()["id"]
    assert api.get(f"/exports/{export_id}", headers=requester).status_code == 200
    assert api.get(f"/exports?batch_id={world['batch_a1']}", headers=requester).status_code == 200
    download = api.get(f"/exports/{export_id}/download", headers=requester)
    assert download.status_code == 200
    assert document_id.encode() in download.content
