"""Kiểm thử bổ sung Sprint 4: file trùng, file lỗi, dữ liệu OCR sai và quyền truy cập thu hồi."""
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import main, worker
from app.db import SessionLocal
from app.domain_models import ExtractedField, ExtractionRun, TaxEntity
from app.extraction import extract_processor
from app.models import Client, Document, Engagement, ProcessingJob, UserCredential, UserEngagementRole
from app.passwords import hash_password

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE_XML = (FIXTURES / "xml" / "tct_hdon_01_vat10_standard.xml").read_bytes()
SAMPLE_PNG = (FIXTURES / "images" / "invoice_scan_clean.png").read_bytes()


def _setup_client_and_batch(api, name: str, tax_id: str, engagement_id: str) -> tuple[str, str]:
    c_res = api.post(
        "/clients",
        json={"name": name, "tax_id": tax_id},
        headers={"X-User": "sprint4.tester"},
    )
    assert c_res.status_code == 201
    client_id = c_res.json()["id"]
    b_res = api.post(
        "/batches",
        json={"client_id": client_id, "engagement_id": engagement_id},
        headers={"X-User": "sprint4.tester", "X-Client-Ids": client_id},
    )
    assert b_res.status_code == 201
    return client_id, b_res.json()["id"]


def test_duplicate_upload_same_client_shares_document_and_single_job(api):
    """Upload trùng nội dung trong cùng Client trả về duplicate=True và không tạo ProcessingJob thứ 2."""
    client_id, batch_id = _setup_client_and_batch(api, "Cty Duplicate Same", "0108877665", "ENG-S4-DUP1")
    headers = {"X-User": "sprint4.tester", "X-Client-Ids": client_id}

    res1 = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": "dup-key-1"},
        files={"file": ("hdon_lan_1.xml", SAMPLE_XML, "application/xml")},
    )
    assert res1.status_code == 201
    doc1 = res1.json()
    assert doc1["duplicate"] is False

    res2 = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": "dup-key-2"},
        files={"file": ("hdon_lan_2.xml", SAMPLE_XML, "application/xml")},
    )
    assert res2.status_code in (200, 201)
    doc2 = res2.json()
    assert doc2["duplicate"] is True
    assert doc2["document_id"] == doc1["document_id"]

    with SessionLocal() as db:
        jobs_for_doc = db.scalars(
            select(ProcessingJob).where(ProcessingJob.document_id == doc1["document_id"])
        ).all()
        assert len(jobs_for_doc) == 1


def test_duplicate_upload_across_clients_keeps_separate_documents_and_jobs(api):
    """Cùng 1 file nhưng upload vào 2 Client khác nhau phải tách document_id và job độc lập."""
    client_a, batch_a = _setup_client_and_batch(api, "Cty Client A", "0108877665", "ENG-S4-A")
    client_b, batch_b = _setup_client_and_batch(api, "Cty Client B", "0317665544", "ENG-S4-B")

    res_a = api.post(
        f"/batches/{batch_a}/documents",
        headers={"X-User": "user.a", "X-Client-Ids": client_a, "Idempotency-Key": "cross-a"},
        files={"file": ("shared_invoice.xml", SAMPLE_XML, "application/xml")},
    )
    res_b = api.post(
        f"/batches/{batch_b}/documents",
        headers={"X-User": "user.b", "X-Client-Ids": client_b, "Idempotency-Key": "cross-b"},
        files={"file": ("shared_invoice.xml", SAMPLE_XML, "application/xml")},
    )
    assert res_a.status_code == 201 and res_b.status_code == 201
    doc_a = res_a.json()
    doc_b = res_b.json()
    assert doc_a["duplicate"] is False
    assert doc_b["duplicate"] is False
    assert doc_a["document_id"] != doc_b["document_id"]

    # User A không thể xem document của Client B dù là cùng nội dung file
    cross_res = api.get(
        f"/documents/{doc_b['document_id']}",
        headers={"X-User": "user.a", "X-Client-Ids": client_a},
    )
    assert cross_res.status_code == 404


def test_ocr_garbled_output_without_tax_fields_does_not_fabricate_fields(api):
    """Khi OCR đọc ra dữ liệu sai/rác (không có mã số thuế, số tiền), hệ thống không được tự bịa trường hợp lệ."""
    client_id, batch_id = _setup_client_and_batch(api, "Cty OCR Garbled", "0108877665", "ENG-S4-OCR")
    res = api.post(
        f"/batches/{batch_id}/documents",
        headers={"X-User": "sprint4.tester", "X-Client-Ids": client_id, "Idempotency-Key": "ocr-garbled-1"},
        files={"file": ("scan_garbled.png", SAMPLE_PNG, "image/png")},
    )
    assert res.status_code == 201
    doc_id = res.json()["document_id"]

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="sprint4-worker",
        processor=lambda j, d: extract_processor(
            j, d, ocr_backend=lambda _img: ("### ??? 99999 khong phai hoa don ###", 0.90)
        ),
    )
    assert job_id is not None

    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        doc = db.get(Document, doc_id)
        run = db.scalar(
            select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id)
        )
        assert job.error_code == "client_tax_id_unverified"
        assert doc.status == "quarantined"
        assert run is None

    doc_res = api.get(
        f"/documents/{doc_id}",
        headers={"X-User": "sprint4.tester", "X-Client-Ids": client_id},
    )
    assert doc_res.status_code == 404


def test_empty_file_and_corrupt_xml_rejected_without_job(api):
    """File rỗng 0 byte và XML hỏng cấu trúc bị từ chối ngay khi upload, không sinh ProcessingJob."""
    client_id, batch_id = _setup_client_and_batch(api, "Cty Corrupt Files", "0108877665", "ENG-S4-BAD")
    headers = {"X-User": "sprint4.tester", "X-Client-Ids": client_id}

    res_empty = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": "bad-empty-1"},
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert res_empty.status_code == 400
    assert res_empty.json()["error_code"] == "empty_file"

    res_xml = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": "bad-xml-1"},
        files={"file": ("broken.xml", b"<HDon><DLHDon>", "application/xml")},
    )
    assert res_xml.status_code == 422
    assert res_xml.json()["error_code"] == "corrupt_file"


def test_revoked_user_token_immediately_blocked_from_batch_creation(api):
    """User đăng nhập lấy JWT hợp lệ nhưng bị thu hồi role ngay sau đó phải bị chặn tức thì."""
    client_id, _ = _setup_client_and_batch(api, "Cty Revoke Auth", "0108877665", "ENG-S4-REV")
    username = "sprint4.revoked.user"
    password = "Sprint4Password#2026"

    with SessionLocal() as db:
        db.add(Engagement(client_id=client_id, code="ENG-S4-REV")) if db.get(Engagement, (client_id, "ENG-S4-REV")) is None else None
        db.add(
            UserEngagementRole(
                user_id=username,
                client_id=client_id,
                engagement_id="ENG-S4-REV",
                role="requester",
                granted_by="sprint4-setup",
            )
        )
        db.add(UserCredential(user_id=username, password_hash=hash_password(password), is_active=True))
        db.commit()

    raw_client = TestClient(main.app)
    login_res = raw_client.post("/auth/login", json={"username": username, "password": password})
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]
    bearer = {"Authorization": f"Bearer {token}"}

    # Trước khi thu hồi: tạo batch thành công
    ok_res = raw_client.post("/batches", json={"client_id": client_id, "engagement_id": "ENG-S4-REV"}, headers=bearer)
    assert ok_res.status_code == 201

    # Thu hồi role trong DB
    with SessionLocal() as db:
        grant = db.scalar(select(UserEngagementRole).where(UserEngagementRole.user_id == username))
        grant.revoked_at = datetime.now(timezone.utc)
        db.commit()

    # Sau khi thu hồi: dù còn giữ JWT cũ vẫn bị chặn 403/404 ngay lập tức
    blocked_res = raw_client.post(
        "/batches",
        json={"client_id": client_id, "engagement_id": "ENG-S4-REV"},
        headers=bearer,
    )
    assert blocked_res.status_code in (403, 404)

def test_submission_history_does_not_rewrite_upload_outcome(api):
    client_id, batch_id = _setup_client_and_batch(api, "Cty History", "0108877665", "ENG-S4-HISTORY")
    headers = {"X-User": "sprint4.tester", "X-Client-Ids": client_id, "Idempotency-Key": "history-preserve-1"}
    uploaded = api.post(f"/batches/{batch_id}/documents", headers=headers,
                        files={"file": ("invoice.xml", SAMPLE_XML, "application/xml")})
    assert uploaded.status_code == 201
    document_id = uploaded.json()["document_id"]
    with SessionLocal() as db:
        document = db.get(Document, document_id)
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.document_id == document_id))
        document.status = "quarantined"
        document.triage_decision = "ACCEPT"
        document.triage_reason = "Requester đã xác nhận trước đó"
        document.triage_by = "sprint4.tester"
        document.triage_at = datetime.now(timezone.utc)
        job.error_code = "client_tax_id_unverified"
        db.commit()
    manifest = api.get(f"/batches/{batch_id}/manifest", headers=headers)
    assert manifest.status_code == 200
    item = manifest.json()["items"][0]
    assert item["outcome"] == "accepted"
    assert item["status"] == "quarantined"
    assert item["pipeline_reason"] == "client_tax_id_unverified"
    assert item["file_name"] == "invoice.xml"
    assert item["document_id"] is None
    assert manifest.json()["by_outcome"] == {"accepted": 1}
    history = api.get("/submissions", headers=headers)
    row = next(x for x in history.json()["items"] if x["submission_id"] == item["submission_id"])
    assert row["outcome"] == "accepted"
    assert row["status"] == "quarantined"
    assert row["pipeline_reason"] == "client_tax_id_unverified"
    with SessionLocal() as db:
        document = db.get(Document, document_id)
        assert document.triage_decision == "ACCEPT"
        assert document.triage_reason == "Requester đã xác nhận trước đó"
        assert document.triage_by == "sprint4.tester"
