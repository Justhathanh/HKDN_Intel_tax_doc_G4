import logging

from app import main
from app.worker import process_one
from tests.authz_world import ADMIN, bearer, build_world
from tests.test_background_queue import SAMPLE_XML, _accept_file, _setup_env


def test_api_client_creation_omits_sensitive_values(api, caplog):
    build_world(api)
    headers = bearer(ADMIN)
    body = {"name": "PRIVATE-CLIENT-G4T95", "tax_id": "0000000095"}

    caplog.clear()
    with caplog.at_level(logging.INFO):
        response = api.post("/clients", headers=headers, json=body)

    assert response.status_code == 201, response.text
    correlation_id = response.headers["X-Correlation-ID"]
    assert correlation_id

    # Phải có dòng log của chính thao tác này, nếu không các assert "không lộ" bên dưới luôn đúng một cách rỗng.
    audit_lines = [line for line in caplog.text.splitlines() if "audit_event action=client_created" in line]
    assert len(audit_lines) == 1, caplog.text
    assert "outcome=success" in audit_lines[0]
    assert f"correlation_id={correlation_id}" in audit_lines[0]

    token = headers["Authorization"].split()[-1]
    for value in (body["name"], body["tax_id"], token):
        assert value not in caplog.text


def test_worker_failure_omits_document_and_raw_exception(tmp_path, monkeypatch, caplog):
    session_factory, store, _, batch_id, user = _setup_env(tmp_path)
    monkeypatch.setattr(main, "store", store)

    marker = "PRIVATE-DOCUMENT-G4T95"
    data = SAMPLE_XML.replace(b"01/GTGT", marker.encode())
    assert marker.encode() in data
    _accept_file(session_factory, batch_id, user, "sample.xml", data, "idem-redact")

    def failing_processor(job, content):
        raise RuntimeError("PRIVATE-EXCEPTION-G4T95 " + content.decode())

    caplog.clear()
    with caplog.at_level(logging.INFO):
        job_id = process_one(
            session_factory, store, "test-worker", processor=failing_processor
        )

    assert job_id is not None
    assert f"job_failed job_id={job_id}" in caplog.text
    assert "error_code=internal_error" in caplog.text
    for value in (marker, "PRIVATE-EXCEPTION-G4T95", "Traceback (most recent call last)"):
        assert value not in caplog.text
