"""Runtime validation of upload, integrity, document, submission, manifest, and job APIs."""

from app import main
from app.db import SessionLocal
from app.worker import process_one
from tests.authz_world import bearer, build_world, clean_copy, upload


def test_document_upload_integrity_history_and_job_lifecycle(api):
    world = build_world(api)
    content = clean_copy("0000789")
    received = upload(api, "req-a", world["batch_a1"], "hoa_don_kiem_thu_0000789.xml", content)
    assert received.status_code == 201, received.text
    receipt = received.json()
    document_id = receipt["document_id"]
    submission_id = receipt["submission_id"]

    job_id = process_one(SessionLocal, main.store, worker_id="runtime-document-test")
    assert job_id is not None
    headers = bearer("req-a")

    assert api.get("/documents", headers=headers).status_code == 200
    assert api.get(f"/documents/{document_id}", headers=headers).status_code == 200
    assert api.get(f"/documents/{document_id}/status", headers=headers).status_code == 200
    assert api.get(f"/documents/{document_id}/extraction", headers=headers).status_code == 200
    assert api.get(f"/documents/{document_id}/integrity", headers=headers).json()["integrity"] == "verified"
    original = api.get(f"/documents/{document_id}/original", headers=headers)
    assert original.status_code == 200 and original.content == content

    jobs = api.get(f"/documents/{document_id}/jobs", headers=headers)
    assert jobs.status_code == 200 and jobs.json()["latest"]["job_id"] == job_id
    assert api.get(f"/jobs/{job_id}", headers=headers).status_code == 200
    assert api.get("/jobs/dead-letter", headers=bearer("mgr-a")).status_code == 200
    assert api.get("/submissions", headers=headers).status_code == 200
    assert api.get(f"/batches/{world['batch_a1']}/manifest", headers=headers).status_code == 200
    assert api.get(f"/batches/{world['batch_a1']}/review-status",
                   headers=bearer("mgr-a")).status_code == 200
    assert api.get(f"/clients/{world['client']['A']}/engagements/E1/review-status",
                   headers=bearer("mgr-a")).status_code == 200

    rejected = upload(api, "req-a", world["batch_a1"], "khong-ho-tro.exe", b"synthetic invalid file")
    assert rejected.status_code == 415, rejected.text
    rejected_id = rejected.json()["submission_id"]
    assert api.delete(f"/submissions/{rejected_id}", headers=headers).status_code == 204
    assert api.delete(f"/submissions/{submission_id}", headers=headers).status_code == 409

    # Reviewer cannot manually retry; the engagement manager can.
    assert api.post(f"/jobs/{world['job_dlq']}/retry", headers=bearer("rev-a")).status_code == 403
    retry = api.post(f"/jobs/{world['job_dlq']}/retry", headers=bearer("mgr-a"))
    assert retry.status_code in (200, 201), retry.text
