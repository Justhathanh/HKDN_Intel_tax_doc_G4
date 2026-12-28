"""Kiểm thử theo dõi trạng thái xử lý tài liệu và lịch sử StateEvent (G4T-5 / ST04)."""
from pathlib import Path

from app import jobs
from app import main as main_mod
from app import worker
from app.db import SessionLocal
from app.states import State
from app.storage import LocalWriteOnceStore

SAMPLE_XML = (
    Path(__file__).resolve().parents[1]
    / "tests"
    / "fixtures"
    / "tct_hdon_01_vat10_standard.xml"
)

VALID_XML_BYTES = (
    SAMPLE_XML.read_bytes()
    if SAMPLE_XML.exists()
    else b"""<?xml version="1.0" encoding="UTF-8"?>
<HDon>
  <DLHDon>
    <TTChung>
      <PBan>2.0.1</PBan>
      <THDon>H\xc3\xb3a \xc4\x91\xc6\xa1n gi\xc3\xa1 tr\xe1\xbb\x8b gia t\xc4\x83ng</THDon>
      <KHMSHDon>1</KHMSHDon>
      <KHHDon>C24TAA</KHHDon>
      <SHDon>0000123</SHDon>
      <NLap>2026-12-01</NLap>
      <DVTTe>VND</DVTTe>
    </TTChung>
    <NDHDon>
      <NBan><Ten>Cong ty Ban</Ten><MST>0101234567</MST></NBan>
      <NMua><Ten>Cong ty Mua</Ten><MST>0309876543</MST></NMua>
      <TToan>
        <TgTCThue>1000000</TgTCThue>
        <TgTThue>1000000</TgTThue>
        <TgTTTBSo>2000000</TgTTTBSo>
      </TToan>
    </NDHDon>
  </DLHDon>
</HDon>"""
)


def _create_batch(api) -> tuple[str, str]:
    c = api.post(
        "/clients",
        headers={"X-User": "admin"},
        json={"name": "Cong ty Mua", "tax_id": "0309876543"},
    ).json()
    b = api.post(
        "/batches",
        headers={"X-User": "requester", "X-Client-Ids": c["id"]},
        json={"client_id": c["id"], "engagement_id": "ENG-2026"},
    ).json()
    return c["id"], b["id"]


def test_document_status_lifecycle_success(api, tmp_path: Path):
    prev_store = main_mod.store
    store = LocalWriteOnceStore(tmp_path / "originals")
    main_mod.store = store
    try:
        client_id, batch_id = _create_batch(api)
        auth_headers = {"X-User": "requester", "X-Client-Ids": client_id}
        manager_headers = {
            "X-User": "manager",
            "X-Business-Role": "engagement_manager",
            "X-Client-Ids": client_id,
        }

        res = api.post(
            f"/batches/{batch_id}/documents",
            headers={**auth_headers, "Idempotency-Key": "idem-g4t5-ok-1"},
            files={"file": ("invoice.xml", VALID_XML_BYTES, "application/xml")},
        )
        assert res.status_code == 201
        doc_id = res.json()["document_id"]
        assert res.json()["status"] == State.RECEIVED

        # 1. Trước khi worker chạy: status = received, có 1 event upload
        st1 = api.get(f"/documents/{doc_id}/status", headers=auth_headers).json()
        assert st1["status"] == State.RECEIVED
        assert st1["latest_job_status"] == "queued"
        assert st1["latest_error"] is None
        assert len(st1["events"]) == 1
        assert st1["events"][0]["from_state"] is None
        assert st1["events"][0]["to_state"] == State.RECEIVED

        # 2. Chạy worker xử lý
        processed_job_id = worker.process_one(SessionLocal, store, worker_id="worker-test-1")
        assert processed_job_id is not None

        # 3. Sau khi worker chạy xong: status = needs_review, đủ 3 event theo đúng thứ tự
        st2 = api.get(f"/documents/{doc_id}/status", headers=auth_headers).json()
        assert st2["status"] == State.NEEDS_REVIEW
        assert st2["latest_job_status"] == "succeeded"
        assert st2["latest_error"] is None
        transitions = [(e["from_state"], e["to_state"]) for e in st2["events"]]
        assert transitions == [
            (None, State.RECEIVED),
            (State.RECEIVED, State.PROCESSING),
            (State.PROCESSING, State.NEEDS_REVIEW),
        ]
        assert st2["events"][-1]["actor"] == "worker-test-1"
        assert st2["events"][-1]["reason"] == "processing_succeeded"
    finally:
        main_mod.store = prev_store


def test_document_status_records_failure_and_allows_retry(api, tmp_path: Path):
    prev_store = main_mod.store
    store = LocalWriteOnceStore(tmp_path / "originals")
    main_mod.store = store
    try:
        client_id, batch_id = _create_batch(api)
        auth_headers = {"X-User": "requester", "X-Client-Ids": client_id}
        manager_headers = {
            "X-User": "manager",
            "X-Business-Role": "engagement_manager",
            "X-Client-Ids": client_id,
        }

        res = api.post(
            f"/batches/{batch_id}/documents",
            headers={**auth_headers, "Idempotency-Key": "idem-g4t5-fail-1"},
            files={"file": ("invoice_err.xml", VALID_XML_BYTES, "application/xml")},
        )
        assert res.status_code == 201
        doc_id = res.json()["document_id"]

        def _failing_processor(_job, _data):
            raise jobs.JobError("xml_malformed")

        job_id = worker.process_one(
            SessionLocal, store, worker_id="worker-test-err", processor=_failing_processor
        )
        assert job_id is not None

        st = api.get(f"/documents/{doc_id}/status", headers=auth_headers).json()
        assert st["status"] == State.FAILED
        assert st["latest_job_status"] == "dead_letter"
        assert st["latest_error"]["code"] == "xml_malformed"
        assert st["latest_error"]["retryable"] is False
        assert st["events"][-1]["reason"] == "processing_failed:xml_malformed"

        # Retry thủ công sau dead_letter -> chuyển lại PROCESSING -> xử lý thành công -> NEEDS_REVIEW
        retry_res = api.post(f"/jobs/{job_id}/retry", headers=manager_headers)
        assert retry_res.status_code == 201
        worker.process_one(SessionLocal, store, worker_id="worker-test-retry")

        st_after = api.get(f"/documents/{doc_id}/status", headers=auth_headers).json()
        assert st_after["status"] == State.NEEDS_REVIEW
        assert st_after["latest_job_status"] == "succeeded"
        transitions = [(e["from_state"], e["to_state"]) for e in st_after["events"]]
        assert transitions == [
            (None, State.RECEIVED),
            (State.RECEIVED, State.PROCESSING),
            (State.PROCESSING, State.FAILED),
            (State.FAILED, State.PROCESSING),
            (State.PROCESSING, State.NEEDS_REVIEW),
        ]
    finally:
        main_mod.store = prev_store
        