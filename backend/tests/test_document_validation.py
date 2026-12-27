"""Test kiểm tra cả chứng từ (G4T-30). Mỗi kiểm tra có ca đạt và không đạt.

Dữ liệu lấy từ mẫu XML chính thức trong tests/fixtures (G4T-42), sửa MỘT giá trị ngay trong test.
"""
import json
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app import main
from app.db import SessionLocal
from app.document_validation import (
    NOT_CHECKED_RULE,
    amounts_match,
    document_findings,
    document_verdict,
    not_checked_finding,
    tolerance_for,
)
from app.domain_models import DocumentValidation, ExtractionRun
from app.models import ProcessingJob
from app.worker import process_one
from app.xml_parser import parse_invoice_xml

FIXTURES = Path(__file__).parent / "fixtures"
GROUND_TRUTH = json.loads((FIXTURES / "ground_truth.json").read_text(encoding="utf-8"))["files"]
XML_OK = sorted(k for k, v in GROUND_TRUTH.items() if v.get("format") == "xml" and not v.get("expected_error"))
STANDARD = "tct_hdon_01_vat10_standard.xml"
MULTI_RATE = "tct_hdon_02_vat8_multi_rate.xml"
REPLACEMENT = "tct_hdon_05_replacement.xml"


def _xml(name: str) -> str:
    return (FIXTURES / GROUND_TRUTH[name]["relative_path"]).read_text(encoding="utf-8")


def _findings(name: str, old: str | None = None, new: str | None = None, client_tax_id: str | None = None):
    data = _xml(name)
    if old is not None:
        assert old in data, old
        data = data.replace(old, new, 1)
    result = parse_invoice_xml(data.encode(), client_tax_id or GROUND_TRUTH[name]["client_tax_id"])
    return {f["rule_code"]: f for f in document_findings(result)}


def _status(findings, rule):
    return findings[rule]["status"]


@pytest.mark.parametrize("name", XML_OK)
def test_official_samples_pass_whole_document(name):
    findings = _findings(name)
    assert document_verdict(findings.values()) == "passed", findings
    assert all(f["details"]["blocking"] is True for f in findings.values())


# ---------- Đủ trường bắt buộc, không xung đột ----------

def test_required_fields_missing_fails():
    number = GROUND_TRUTH[STANDARD]["fields"]["invoice_number"]
    findings = _findings(STANDARD, f"<SHDon>{number}</SHDon>", "<SHDon></SHDon>")
    assert _status(findings, "required_fields_present") == "failed"
    assert findings["required_fields_present"]["details"]["missing"] == ["invoice_number"]
    assert document_verdict(findings.values()) == "failed"


def test_conflicting_field_fails():
    number = GROUND_TRUTH[STANDARD]["fields"]["invoice_number"]
    findings = _findings(STANDARD, f"<SHDon>{number}</SHDon>", f"<SHDon>{number}</SHDon><SHDon>9{number}</SHDon>")
    assert _status(findings, "no_field_conflicts") == "failed"


# ---------- Tiền trước thuế + VAT = tổng thanh toán, cho phép lệch do làm tròn ----------

def test_totals_within_rounding_tolerance_pass():
    gross = GROUND_TRUTH[STANDARD]["fields"]["gross_total"]
    findings = _findings(STANDARD, f"<TgTTTBSo>{gross}</TgTTTBSo>", f"<TgTTTBSo>{int(gross) + 1}</TgTTTBSo>")
    assert _status(findings, "totals_consistent") == "passed"
    assert findings["totals_consistent"]["details"]["difference"] == "-1"


def test_totals_beyond_tolerance_fail():
    gross = GROUND_TRUTH[STANDARD]["fields"]["gross_total"]
    findings = _findings(STANDARD, f"<TgTTTBSo>{gross}</TgTTTBSo>", f"<TgTTTBSo>{int(gross) + 2}</TgTTTBSo>")
    assert _status(findings, "totals_consistent") == "failed"
    assert document_verdict(findings.values()) == "failed"


def test_totals_skipped_when_amount_missing_not_treated_as_zero():
    findings = _findings("tct_hdon_07_missing_optional.xml")
    assert _status(findings, "totals_consistent") == "skipped"


def test_rounding_policy_per_currency():
    assert tolerance_for("VND") == Decimal("1")
    assert tolerance_for(None) == Decimal("1")
    assert tolerance_for("usd") == Decimal("0.01")
    assert amounts_match(Decimal("12500.00"), Decimal("12500.01"), tolerance_for("USD"))
    assert not amounts_match(Decimal("12500.00"), Decimal("12500.02"), tolerance_for("USD"))


def test_foreign_currency_uses_cent_tolerance():
    findings = _findings("tct_hdon_03_vat0_export_foreign.xml")
    assert _status(findings, "totals_consistent") == "passed"
    assert findings["totals_consistent"]["details"]["tolerance"] == "0.01"


# ---------- Tổng theo từng thuế suất khớp tổng thuế ----------

def test_tax_breakdown_matches_total_tax():
    assert _status(_findings(MULTI_RATE), "tax_breakdown_consistent") == "passed"


def test_tax_breakdown_mismatch_fails():
    data = _xml(MULTI_RATE)
    first_rate_tax = data.split("<LTSuat>", 1)[1].split("<TThue>", 1)[1].split("</TThue>", 1)[0]
    findings = _findings(MULTI_RATE, f"<TThue>{first_rate_tax}</TThue>",
                         f"<TThue>{Decimal(first_rate_tax) + 1000}</TThue>")
    assert _status(findings, "tax_breakdown_consistent") == "failed"


# ---------- Ngày hóa đơn liên quan, chiều mua/bán ----------

def test_related_invoice_date_not_after_issue():
    assert _status(_findings(REPLACEMENT), "related_invoice_date_not_after_issue") == "passed"
    related = GROUND_TRUTH[REPLACEMENT]["fields"]["related_invoice_date"]
    findings = _findings(REPLACEMENT, f"<NLHDCLQuan>{related}</NLHDCLQuan>", "<NLHDCLQuan>2099-12-31</NLHDCLQuan>")
    assert _status(findings, "related_invoice_date_not_after_issue") == "failed"


def test_direction_determined_and_unknown():
    assert _status(_findings(STANDARD), "direction_determined") == "passed"
    findings = _findings(STANDARD, client_tax_id="0000000000")  # khách hàng không phải bên mua hay bán
    assert _status(findings, "direction_determined") == "failed"
    assert findings["direction_determined"]["details"]["direction"] == "unknown"


# ---------- Kết luận cho G4T-98 ----------

def test_verdict_rules():
    passed = {"rule_code": "a", "status": "passed", "details": {"blocking": True}}
    skipped = {"rule_code": "b", "status": "skipped", "details": {"blocking": True}}
    failed_warning = {"rule_code": "c", "status": "failed", "details": {"blocking": False}}
    failed = {"rule_code": "d", "status": "failed", "details": {"blocking": True}}
    assert document_verdict([passed, skipped]) == "passed"
    assert document_verdict([passed, failed_warning]) == "passed"
    assert document_verdict([passed, failed]) == "failed"
    assert document_verdict([not_checked_finding("application/pdf")]) == "not_checked"
    assert document_verdict([]) == "not_checked"


# ---------- Qua worker: gắn với lần extraction; PDF ghi "chưa kiểm tra" ----------

def _upload(api, name: str, data: bytes, tax_id: str) -> tuple[str, dict]:
    head = {"X-User": "u1"}
    cid = api.post("/clients", json={"name": "KH", "tax_id": tax_id}, headers=head).json()["id"]
    head["X-Client-Ids"] = cid
    bid = api.post("/batches", json={"client_id": cid, "engagement_id": "E1"}, headers=head).json()["id"]
    r = api.post(f"/batches/{bid}/documents", files={"file": (name, data)},
                 headers={**head, "Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 201, r.json()
    return r.json()["document_id"], head


def test_worker_links_results_to_extraction_run_and_marks_blocking(api):
    meta = GROUND_TRUTH[STANDARD]
    doc_id, head = _upload(api, STANDARD, _xml(STANDARD).encode(), meta["client_tax_id"])
    job_id = process_one(SessionLocal, main.store, worker_id="w-doc-validation")
    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.job_id == job_id))
        rows = db.scalars(select(DocumentValidation).where(DocumentValidation.document_id == doc_id)).all()
        assert rows and {r.details["extraction_run_id"] for r in rows} == {run.id}
        assert {r.details["job_id"] for r in rows} == {job_id}
        assert all(r.details["blocking"] is True for r in rows)
        assert NOT_CHECKED_RULE not in {r.rule_code for r in rows}

    body = api.get(f"/documents/{doc_id}/extraction", headers=head).json()
    statuses = {v["rule_code"]: v["status"] for v in body["document_validations"]}
    assert statuses["totals_consistent"] == "passed"


def test_worker_records_pdf_as_not_checked(api, monkeypatch):
    monkeypatch.setenv("OCR_ENABLED", "0")
    name = "invoice_digital_text_layer.pdf"
    pdf = (FIXTURES / GROUND_TRUTH[name]["relative_path"]).read_bytes()
    doc_id, head = _upload(api, name, pdf, "0317654321")
    job_id = process_one(SessionLocal, main.store, worker_id="w-doc-validation")
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.job_id == job.id))
        marker = db.scalar(select(DocumentValidation).where(DocumentValidation.document_id == doc_id,
                                                            DocumentValidation.rule_code == NOT_CHECKED_RULE))
        assert marker is None

        rules = set(db.scalars(
            select(DocumentValidation.rule_code).where(
                DocumentValidation.document_id == doc_id,
                DocumentValidation.details["extraction_run_id"].as_string() == run.id,
            )
        ).all())
        assert "document_type_identified" in rules
        assert "required_fields_present" in rules
        assert "no_field_conflicts" in rules
        classification = db.scalar(
            select(DocumentValidation).where(
                DocumentValidation.document_id == doc_id,
                DocumentValidation.rule_code == "document_type_identified",
            )
        )
        assert classification is not None
        assert classification.details["extraction_run_id"] == run.id
    statuses = {v["rule_code"]: v["status"] for v in
                api.get(f"/documents/{doc_id}/extraction", headers=head).json()["document_validations"]}
    assert NOT_CHECKED_RULE not in statuses
    assert "document_type_identified" in statuses
    assert "required_fields_present" in statuses
    assert "no_field_conflicts" in statuses
