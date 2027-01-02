"""Test kiểm tra từng trường (G4T-29). Mỗi quy tắc có ca đúng, sai và thiếu.

Ca tích hợp dùng mẫu XML chính thức trong tests/fixtures (G4T-42), sửa MỘT giá trị ngay trong test.
"""
import json
import uuid
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import main
from app.db import SessionLocal
from app.domain_models import ExtractedField, ExtractionRun, FieldValidation
from app.field_validation import has_blocking, validate_fields
from app.models import ProcessingJob
from app.worker import process_one
from app.xml_parser import ExtractedField as ParsedField
from app.xml_parser import parse_invoice_xml

FIXTURES = Path(__file__).parent / "fixtures"
GROUND_TRUTH = json.loads((FIXTURES / "ground_truth.json").read_text(encoding="utf-8"))["files"]
XML_OK = sorted(k for k, v in GROUND_TRUTH.items() if v.get("format") == "xml" and not v.get("expected_error"))
TODAY = date(2026, 12, 17)


def _field(name, raw, normalized=None, status="present"):
    normalized = raw if normalized is None and status == "present" else normalized
    return ParsedField(field_name=name, raw_value=raw, normalized_value=normalized, field_status=status, xml_path=None)


def _valid_invoice(**override):
    values = {
        "seller_tax_id": "0109988776", "buyer_tax_id": "0108877665", "invoice_number": "0000045",
        "invoice_series": "1C26TNN", "issue_date": "2026-03-15", "net_total": "45000000",
        "tax_total": "4500000", "gross_total": "49500000", "buyer_name": "Demo buyer",
    }
    values.update(override)
    return [_field(k, v) if v is not None else _field(k, None, None, "missing") for k, v in values.items()]


def _checks(fields, name):
    return [c for c in validate_fields(fields, today=TODAY) if c.field_name == name]


def _only(fields, name):
    found = _checks(fields, name)
    assert len(found) == 1, found
    return found[0]


def test_valid_invoice_has_no_blocking_result():
    checks = validate_fields(_valid_invoice(), today=TODAY)
    assert {c.status for c in checks} == {"passed"}
    assert not has_blocking(checks)


# ---------- MST ----------

@pytest.mark.parametrize("value", ["0109988776", "0105667788-002"])
def test_tax_id_valid(value):
    assert _only(_valid_invoice(seller_tax_id=value), "seller_tax_id").status == "passed"


@pytest.mark.parametrize("value", ["010998877", "01099887761", "0105667788-02", "MST0109988", "0105667788/002"])
def test_tax_id_wrong_format_is_blocking(value):
    check = _only(_valid_invoice(seller_tax_id=value), "seller_tax_id")
    assert (check.rule_code, check.status, check.blocking) == ("tax_id_format", "failed", True)


def test_tax_id_rejected_by_parser_still_reported_from_raw_value():
    fields = _valid_invoice()
    fields[0] = _field("seller_tax_id", "0109-988-776", None, "needs_review")
    check = _only(fields, "seller_tax_id")
    assert (check.status, check.actual_value) == ("failed", "0109-988-776")


def test_personal_id_12_digits_is_warning_not_blocking():
    check = _only(_valid_invoice(buyer_tax_id="079123456789"), "buyer_tax_id")
    assert (check.status, check.blocking) == ("warning", False)


def test_seller_tax_id_missing_is_blocking_buyer_missing_is_not_checked():
    assert _only(_valid_invoice(seller_tax_id=None), "seller_tax_id").rule_code == "required_present"
    fields = [f for f in _valid_invoice() if f.field_name != "buyer_tax_id"]
    fields.append(_field("buyer_tax_id", None, None, "not_present"))
    assert _checks(fields, "buyer_tax_id") == []


# ---------- Số hóa đơn ----------

@pytest.mark.parametrize("value", ["0000045", "1", "12345678"])
def test_invoice_number_valid(value):
    assert _only(_valid_invoice(invoice_number=value), "invoice_number").status == "passed"


@pytest.mark.parametrize("value", ["123456789", "AB123", "00 45", "-1"])
def test_invoice_number_wrong_format(value):
    check = _only(_valid_invoice(invoice_number=value), "invoice_number")
    assert (check.rule_code, check.status) == ("invoice_number_format", "failed")


def test_invoice_number_missing():
    check = _only(_valid_invoice(invoice_number=None), "invoice_number")
    assert (check.rule_code, check.status) == ("required_present", "failed")


def test_invoice_number_conflict_is_blocking():
    fields = _valid_invoice()
    fields[2] = _field("invoice_number", "0000045", None, "conflict")
    check = _only(fields, "invoice_number")
    assert (check.rule_code, check.status) == ("no_conflict", "failed")


# ---------- Ký hiệu ----------

@pytest.mark.parametrize("value", ["1C26TNN", "C26TAA", "2K26MHK"])
def test_invoice_series_valid(value):
    assert _only(_valid_invoice(invoice_series=value), "invoice_series").status == "passed"


@pytest.mark.parametrize("value", ["1A26TNN", "1C2TNN", "1C26ZNN", "1C26TNNN", "AB"])
def test_invoice_series_wrong_format(value):
    check = _only(_valid_invoice(invoice_series=value), "invoice_series")
    assert (check.rule_code, check.status) == ("invoice_series_format", "failed")


def test_invoice_series_missing():
    check = _only(_valid_invoice(invoice_series=None), "invoice_series")
    assert (check.rule_code, check.status) == ("required_present", "failed")


def test_invoice_series_year_differs_from_issue_date_is_warning():
    check = _only(_valid_invoice(invoice_series="1C25TNN"), "invoice_series")
    assert (check.rule_code, check.status) == ("invoice_series_year", "warning")


# ---------- Ngày lập ----------

def test_issue_date_valid_and_today_allowed():
    assert _only(_valid_invoice(), "issue_date").status == "passed"
    assert _only(_valid_invoice(issue_date=TODAY.isoformat()), "issue_date").status == "passed"


def test_issue_date_in_future_is_blocking():
    check = _only(_valid_invoice(issue_date="2026-12-18"), "issue_date")
    assert (check.rule_code, check.status) == ("issue_date_not_future", "failed")


def test_issue_date_unreadable_is_blocking():
    fields = _valid_invoice()
    fields[4] = _field("issue_date", "15/03/2026", None, "needs_review")
    check = _only(fields, "issue_date")
    assert (check.rule_code, check.status, check.actual_value) == ("issue_date_valid", "failed", "15/03/2026")


def test_issue_date_missing():
    check = _only(_valid_invoice(issue_date=None), "issue_date")
    assert (check.rule_code, check.status) == ("required_present", "failed")


# ---------- Số tiền ----------

@pytest.mark.parametrize("value", ["0", "49500000", "12500.00"])
def test_amount_valid(value):
    assert _only(_valid_invoice(gross_total=value), "gross_total").status == "passed"


def test_amount_negative_is_blocking():
    check = _only(_valid_invoice(net_total="-100"), "net_total")
    assert (check.rule_code, check.status) == ("amount_non_negative", "failed")


def test_amount_not_a_number_is_blocking():
    fields = _valid_invoice()
    fields[7] = _field("gross_total", "49,500,000", None, "needs_review")
    check = _only(fields, "gross_total")
    assert (check.rule_code, check.status) == ("amount_valid", "failed")


def test_amount_missing_required_and_optional():
    assert _only(_valid_invoice(gross_total=None), "gross_total").rule_code == "required_present"
    fields = [f for f in _valid_invoice() if f.field_name != "net_total"] + [
        _field("net_total", None, None, "not_present")]
    assert _checks(fields, "net_total") == []


def test_tax_breakdown_amounts_checked():
    fields = _valid_invoice() + [_field("tax_breakdown[1].tax_amount", "-5")]
    assert _only(fields, "tax_breakdown[1].tax_amount").status == "failed"


# ---------- Độ tin cậy OCR ----------

def test_low_confidence_ocr_field_is_warning_not_auto_passed():
    field = SimpleNamespace(field_name="invoice_number", raw_value="0000045", normalized_value="0000045",
                            field_status="needs_review", extraction_method="ocr")
    fields = [f for f in _valid_invoice() if f.field_name != "invoice_number"] + [field]
    statuses = {c.rule_code: c.status for c in _checks(fields, "invoice_number")}
    assert statuses == {"confidence_threshold": "warning", "invoice_number_format": "passed"}


def test_required_field_absent_from_extractor_output_is_reported():
    fields = [f for f in _valid_invoice() if f.field_name != "invoice_series"]
    check = _only(fields, "invoice_series")
    assert (check.rule_code, check.status) == ("required_present", "failed")


# ---------- Mẫu chính thức ----------

@pytest.mark.parametrize("name", XML_OK)
def test_official_samples_have_no_blocking_field(name):
    meta = GROUND_TRUTH[name]
    result = parse_invoice_xml((FIXTURES / meta["relative_path"]).read_bytes(), meta["client_tax_id"])
    blocking = [c for c in validate_fields(result.fields, today=TODAY) if c.blocking]
    assert blocking == []


# ---------- Qua worker và API ----------

def _upload(api, name: str, data: bytes, tax_id: str) -> tuple[str, dict]:
    head = {"X-User": "u1"}
    cid = api.post("/clients", json={"name": "KH", "tax_id": tax_id}, headers=head).json()["id"]
    head["X-Client-Ids"] = cid
    bid = api.post("/batches", json={"client_id": cid, "engagement_id": "E1"}, headers=head).json()["id"]
    r = api.post(f"/batches/{bid}/documents", files={"file": (name, data)},
                 headers={**head, "Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 201, r.json()
    return r.json()["document_id"], head


def test_worker_saves_field_validations_and_api_returns_them(api):
    name = "tct_hdon_01_vat10_standard.xml"
    meta = GROUND_TRUTH[name]
    bad_tax_id = "01099887"  # 8 số: sai định dạng
    data = (FIXTURES / meta["relative_path"]).read_text(encoding="utf-8").replace(
        f"<MST>{meta['fields']['seller_tax_id']}</MST>", f"<MST>{bad_tax_id}</MST>", 1).encode()
    doc_id, head = _upload(api, name, data, meta["client_tax_id"])

    job_id = process_one(SessionLocal, main.store, worker_id="w-field-validation")
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.job_id == job.id))
        fields = {f.field_name: f for f in db.scalars(
            select(ExtractedField).where(ExtractedField.extraction_run_id == run.id))}
        # Không ghi đè giá trị gốc: trường sai vẫn giữ nguyên chuỗi đọc được
        assert fields["seller_tax_id"].raw_value == bad_tax_id
        rows = db.scalars(select(FieldValidation).where(
            FieldValidation.extracted_field_id == fields["seller_tax_id"].id)).all()
        assert [(r.rule_code, r.status) for r in rows] == [("tax_id_format", "failed")]
        assert rows[0].message and rows[0].actual_value == bad_tax_id

    body = api.get(f"/documents/{doc_id}/extraction", headers=head).json()
    field_names = {f["id"]: f["field_name"] for f in body["fields"]}
    results = {(field_names[v["extracted_field_id"]], v["rule_code"]): v["status"] for v in body["field_validations"]}
    assert results[("seller_tax_id", "tax_id_format")] == "failed"
    assert results[("invoice_number", "invoice_number_format")] == "passed"
    assert results[("issue_date", "issue_date_valid")] == "passed"
    assert all(v["message"] for v in body["field_validations"])
