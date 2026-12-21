"""Deletion is limited to a sender-owned technical rejection with no Document row."""
from tests.authz_world import bearer, build_world, clean_copy, upload


def test_only_technical_rejected_submission_can_be_deleted(api):
    world = build_world(api)
    rejected = upload(api, "req-a", world["batch_a1"], "not-an-invoice.exe", b"not a supported invoice")
    assert rejected.status_code == 415, rejected.text
    rejected_id = rejected.json()["submission_id"]

    denied = api.delete(f"/submissions/{rejected_id}", headers=bearer("req-a2"))
    assert denied.status_code == 404

    deleted = api.delete(f"/submissions/{rejected_id}", headers=bearer("req-a"))
    assert deleted.status_code == 204
    manifest = api.get(f"/batches/{world['batch_a1']}/manifest", headers=bearer("req-a"))
    assert rejected_id not in manifest.text

    accepted = upload(api, "req-a", world["batch_a1"], "accepted.xml", clean_copy("0000099"))
    assert accepted.status_code == 201, accepted.text
    accepted_id = accepted.json()["submission_id"]
    cannot_delete = api.delete(f"/submissions/{accepted_id}", headers=bearer("req-a"))
    assert cannot_delete.status_code == 409
