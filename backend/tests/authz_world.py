"""Dựng dữ liệu phân quyền cho test G4T-94 bằng API thật và token thật (không qua LegacyHeaderClient).

Khách hàng A (2 engagement E1, E2) và khách hàng B (E1). Hóa đơn lấy từ dataset chính thức G4T-42; file
`<kiem-tra/>` là XML kỹ thuật trung tính dùng để tạo một job dead letter.
"""
import json
import uuid
from pathlib import Path

from app import main, jobs
from app.auth import issue_dev_token
from app.db import SessionLocal
from app.models import ProcessingJob, UserAccount, UserSystemRole
from app.worker import default_processor, process_one

FIXTURES = Path(__file__).parent / "fixtures"
GROUND_TRUTH = json.loads((FIXTURES / "ground_truth.json").read_text(encoding="utf-8"))["files"]
INVOICE_1 = "tct_hdon_01_vat10_standard.xml"
INVOICE_2 = "tct_hdon_02_vat8_multi_rate.xml"
INVOICE_3 = "tct_hdon_03_vat0_export_foreign.xml"
NEUTRAL_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<HSoThueDTu><HSoKhaiThue><TTinChung><TTinTKhaiThue><TKhaiThue><maTKhai>01/GTGT</maTKhai></TKhaiThue></TTinTKhaiThue></TTinChung></HSoKhaiThue></HSoThueDTu>
"""

ADMIN = "admin-1"
# user -> (khách hàng, engagement, role)
GRANTS = {
    "req-a": ("A", "E1", "requester"),
    "req-a2": ("A", "E1", "requester"),
    "req-a-e2": ("A", "E2", "requester"),
    "req-b": ("B", "E1", "requester"),
    "rev-a": ("A", "E1", "reviewer"),
    "mgr-a": ("A", "E1", "engagement_manager"),
    "mgr-a-e2": ("A", "E2", "engagement_manager"),
    "rev-a-e2": ("A", "E2", "reviewer"),
    "mgr-b": ("B", "E1", "engagement_manager"),
}


def bearer(user_id: str) -> dict:
    return {"Authorization": f"Bearer {issue_dev_token(user_id)}"}


def invoice(name: str) -> bytes:
    return (FIXTURES / GROUND_TRUTH[name]["relative_path"]).read_bytes()


def clean_copy(number: str) -> bytes:
    """Bản sao INVOICE_1 (sạch, đi thẳng READY_FOR_REVIEW) với số hóa đơn khác, để có thêm hồ sơ duyệt được."""
    return (invoice(INVOICE_1).replace(b"<SHDon>0000045<", f"<SHDon>{number}<".encode())
            .replace(b"1C26TNN0000045<", f"1C26TNN{number}<".encode()))


def upload(api, user: str, batch_id: str, name: str, data: bytes):
    return api.post(f"/batches/{batch_id}/documents", files={"file": (name, data)},
                    headers={**bearer(user), "Idempotency-Key": str(uuid.uuid4())})


def latest_job(api, user: str, document_id: str) -> str:
    return api.get(f"/documents/{document_id}/jobs", headers=bearer(user)).json()["latest"]["job_id"]


def build_world(api) -> dict:
    with SessionLocal() as db:
        db.add(UserAccount(user_id=ADMIN, display_name=ADMIN, business_role=None, is_active=True))
        db.add(UserSystemRole(user_id=ADMIN, role="administrator", granted_by="test-setup"))
        for user, (_, _, role) in GRANTS.items():
            db.add(UserAccount(user_id=user, display_name=user, business_role=role, is_active=True))
        db.commit()
    admin = bearer(ADMIN)
    w: dict = {"client": {}, "grant_id": {}}
    for key, inv in (("A", INVOICE_1), ("B", INVOICE_2)):
        r = api.post("/clients", json={"name": f"Khach hang {key}", "tax_id": GROUND_TRUTH[inv]["client_tax_id"]},
                     headers=admin)
        assert r.status_code == 201, r.text
        w["client"][key] = r.json()["id"]
    for key, eng in (("A", "E1"), ("A", "E2"), ("B", "E1")):
        r = api.post("/admin/engagements", json={"client_id": w["client"][key], "code": eng}, headers=admin)
        assert r.status_code == 201, r.text
    for user, (key, eng, role) in GRANTS.items():
        r = api.post("/admin/engagement-roles", headers=admin,
                     json={"user_id": user, "client_id": w["client"][key], "engagement_id": eng})
        assert r.status_code == 201, r.text
        w["grant_id"][user] = r.json()["id"]

    def batch(user: str, key: str, eng: str) -> str:
        r = api.post("/batches", json={"client_id": w["client"][key], "engagement_id": eng}, headers=bearer(user))
        assert r.status_code == 201, r.text
        return r.json()["id"]

    w["batch_a1"] = batch("req-a", "A", "E1")
    w["batch_a2"] = batch("req-a-e2", "A", "E2")
    w["batch_b1"] = batch("req-b", "B", "E1")

    def doc(user: str, batch_id: str, name: str, data: bytes) -> str:
        r = upload(api, user, batch_id, name, data)
        assert r.status_code in (200, 201), r.text
        return r.json()["document_id"]

    w["doc_req_a"] = doc("req-a", w["batch_a1"], INVOICE_1, invoice(INVOICE_1))
    w["doc_req_a2"] = doc("req-a2", w["batch_a1"], INVOICE_3, invoice(INVOICE_3))
    w["doc_b"] = doc("req-b", w["batch_b1"], INVOICE_2, invoice(INVOICE_2))
    # T?o DLQ c? ki?m so?t: l?i n?i b? sau khi upload h?p l?.
    dlq_data = invoice(INVOICE_1) + bytes([10])
    w["doc_dlq"] = doc("req-a", w["batch_a1"], "kiem_tra_dlq.xml", dlq_data)

    # Ch? job c?a doc_dlq c? m?t l??t th?.
    with SessionLocal() as db:
        dlq_job = db.query(ProcessingJob).filter_by(
            document_id=w["doc_dlq"], job_type="extract"
        ).one()
        dlq_job.max_attempts = 1
        db.commit()

    def authz_processor(job, data):
        if job.document_id == w["doc_dlq"]:
            raise jobs.JobError("internal_error")
        return default_processor(job, data)

    while process_one(
        SessionLocal, main.store, worker_id="w-authz",
        processor=authz_processor,
    ):
        pass
    w["job_req_a"] = latest_job(api, "req-a", w["doc_req_a"])
    w["job_b"] = latest_job(api, "mgr-b", w["doc_b"])
    w["job_dlq"] = latest_job(api, "req-a", w["doc_dlq"])
    return w
