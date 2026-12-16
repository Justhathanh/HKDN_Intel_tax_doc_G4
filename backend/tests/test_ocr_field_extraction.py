"""Kiểm thử bóc tách trường hóa đơn OCR & ngưỡng tin cậy field-level 0.98 / 0.95 (G4T-96)."""
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app import main, worker
from app.db import SessionLocal
from app.domain_models import DocumentValidation, ExtractedField, ExtractionRun
from app.extraction import extract_processor
from app.ocr_handler import OcrPageResult
from app.ocr_invoice_parser import parse_invoice_ocr_results

FIXTURES = Path(__file__).parent / "fixtures"
GROUND_TRUTH = json.loads((FIXTURES / "ground_truth.json").read_text(encoding="utf-8"))["files"]
SCAN_IMAGE = "invoice_scan_clean.png"


def _make_page(lines: list[tuple[str, float | None]], page_number: int = 1) -> OcrPageResult:
    text = "\n".join(line for line, _ in lines)
    confs = [c for _, c in lines if c is not None]
    avg_conf = round(sum(confs) / len(confs), 4) if confs else None
    return OcrPageResult(
        page_number=page_number,
        raw_text=text,
        text=text,
        char_count=len([c for c in text if not c.isspace()]),
        confidence=avg_conf,
        has_text=True,
        lines=lines,
    )


def test_critical_and_other_fields_pass_at_exact_thresholds():
    page = _make_page(
        [
            ("Mẫu số: 1/001", 0.95),
            ("Ký hiệu: C26TAA", 0.95),
            ("Số: 0000123", 0.98),
            ("Ngày 10 tháng 12 năm 2026", 0.98),
            ("Đơn vị bán hàng: CÔNG TY TNHH ABC", 0.95),
            ("Mã số thuế: 0101234567", 0.98),
            ("Tên đơn vị mua: CÔNG TY CP XYZ", 0.95),
            ("Mã số thuế: 0309876543", 0.98),
            ("Đơn vị tiền tệ: VND", 0.95),
            ("Mã của cơ quan thuế: 00A1B2C3D4E5F6", 0.95),
            ("Cộng tiền hàng: 1.000.000", 0.98),
            ("Tiền thuế GTGT (10%): 100.000", 0.98),
            ("Tổng cộng tiền thanh toán: 1.100.000", 0.98),
        ]
    )
    res = parse_invoice_ocr_results([page])
    assert res.has_fields_needing_review is False

    assert res.field("seller_tax_id").normalized_value == "0101234567"
    assert res.field("seller_tax_id").field_status == "present"
    assert res.field("buyer_tax_id").normalized_value == "0309876543"
    assert res.field("invoice_number").normalized_value == "0000123"
    assert res.field("issue_date").normalized_value == "2026-12-10"
    assert res.field("net_total").normalized_value == "1000000"
    assert res.field("tax_total").normalized_value == "100000"
    assert res.field("gross_total").normalized_value == "1100000"
    assert res.field("seller_name").field_status == "present"
    assert res.field("tax_authority_code").normalized_value == "00A1B2C3D4E5F6"

    totals_finding = next(f for f in res.findings if f["rule_code"] == "totals_consistent")
    assert totals_finding["status"] == "passed"


def test_fields_below_thresholds_or_missing_confidence_require_review():
    page = _make_page(
        [
            ("Số: 0000456", 0.979),
            ("Ngày 05/12/2026", None),
            ("Đơn vị bán hàng: CÔNG TY A", 0.949),
            ("Mã số thuế: 0101234567", 0.99),
            ("Tổng cộng tiền thanh toán: 500.000", 0.98),
        ]
    )
    res = parse_invoice_ocr_results([page])
    assert res.has_fields_needing_review is True

    inv_num = res.field("invoice_number")
    assert inv_num.normalized_value == "0000456"
    assert inv_num.field_status == "needs_review"
    assert inv_num.source_anchor["review_reason"] == "below_confidence_threshold"

    issue_date = res.field("issue_date")
    assert issue_date.normalized_value == "2026-12-05"
    assert issue_date.field_status == "needs_review"
    assert issue_date.source_anchor["review_reason"] == "missing_confidence"

    seller = res.field("seller_name")
    assert seller.field_status == "needs_review"
    assert seller.source_anchor["confidence_threshold"] == pytest.approx(0.95)

    assert res.field("seller_tax_id").field_status == "present"
    assert res.field("gross_total").field_status == "present"
    assert res.field("net_total").field_status == "missing"
    assert res.field("net_total").normalized_value is None


def test_conflicting_values_and_totals_mismatch_flagged():
    page = _make_page(
        [
            ("Số: 0000111", 0.99),
            ("Số: 0000222", 0.99),
            ("Cộng tiền hàng: 1.000.000", 0.99),
            ("Tiền thuế GTGT: 100.000", 0.99),
            ("Tổng cộng tiền thanh toán: 1.200.000", 0.99),
        ]
    )
    res = parse_invoice_ocr_results([page])
    assert res.field("invoice_number").field_status == "conflict"
    assert res.field("invoice_number").normalized_value is None

    totals_finding = next(f for f in res.findings if f["rule_code"] == "totals_consistent")
    assert totals_finding["status"] == "failed"


def test_worker_persists_ocr_fields_and_marks_run_needs_review_when_below_field_threshold(api):
    meta = GROUND_TRUTH[SCAN_IMAGE]
    img_bytes = (FIXTURES / meta["relative_path"]).read_bytes()
    fields_meta = meta.get("fields", {})
    tax_id = meta.get("client_tax_id") or fields_meta.get("buyer_tax_id") or fields_meta.get("seller_tax_id") or "0101234567"

    head = {"X-User": "u-ocr-fields"}
    cid = api.post("/clients", json={"name": "KH Field", "tax_id": tax_id}, headers=head).json()["id"]
    head["X-Client-Ids"] = cid
    bid = api.post("/batches", json={"client_id": cid, "engagement_id": "E-OCR-F"}, headers=head).json()["id"]
    up = api.post(
        f"/batches/{bid}/documents",
        files={"file": (SCAN_IMAGE, img_bytes)},
        headers={**head, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert up.status_code == 201
    doc_id = up.json()["document_id"]

    def line_conf_ocr(_img):
        lines = [
            ("Mã số thuế: 0101234567", 0.99),
            ("Số: 0000888", 0.92),
            ("Ngày 10/12/2026", 0.99),
            ("Đơn vị bán hàng: CÔNG TY DEMO", 0.96),
            ("Tổng cộng tiền thanh toán: 2.200.000", 0.99),
        ]
        return ("\n".join(x[0] for x in lines), 0.97, lines)

    job_id = worker.process_one(
        SessionLocal,
        main.store,
        worker_id="test-worker",
        processor=lambda j, d: extract_processor(j, d, ocr_backend=line_conf_ocr),
    )
    assert job_id is not None

    with SessionLocal() as db:
        run = db.scalar(select(ExtractionRun).where(ExtractionRun.document_id == doc_id, ExtractionRun.job_id == job_id))
        assert run.status == "needs_review"
        assert run.metadata_json["fields_needing_review"] is True

        fields = {
            f.field_name: f
            for f in db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id))
        }
        assert fields["seller_tax_id"].field_status == "present"
        assert fields["seller_tax_id"].normalized_value == "0101234567"
        assert fields["invoice_number"].field_status == "needs_review"
        assert fields["invoice_number"].normalized_value == "0000888"
        assert fields["gross_total"].field_status == "present"
        assert fields["gross_total"].normalized_value == "2200000"

        val_rules = {
            v.rule_code: v.status
            for v in db.scalars(select(DocumentValidation).where(DocumentValidation.document_id == doc_id))
        }
        assert val_rules["ocr_field_confidence_thresholds"] == "failed"




def test_g4t27_normalization_vietnamese_locale_rounding_and_provenance():
    """G4T-27: Chuẩn hóa locale tiếng Việt, làm tròn Decimal, null/invalid và giữ nguyên raw_value."""
    import json
    from app.ocr_handler import OcrPageResult
    from app.ocr_invoice_parser import parse_invoice_ocr_results

    nfd_seller = "Co\u0302ng ty TNHH Thue\u0302\u0301 THTAX"
    lines = [
        ("Mẫu số: 1/001", 0.99),
        ("Ký hiệu: K26TAA", 0.99),
        ("Số: 0000123", 0.99),
        ("Ngày 05 tháng 03 năm 2026", 0.99),
        ("Đơn vị tiền tệ: vnđ", 0.98),
        (f"Đơn vị bán hàng:   {nfd_seller}  ", 0.98),
        ("Mã số thuế: 0312.345.678", 0.99),
        ("Địa chỉ: 123 Nguyễn Huệ, Quận 1, TP.HCM", 0.97),
        ("Tên đơn vị mua: Công ty CP Minh Anh", 0.98),
        ("Mã số thuế: 0109876543-001", 0.99),
        ("Địa chỉ: 45 Lê Lợi, Hà Nội", 0.97),
        ("1 | Tư vấn thuế điện tử | Gói | 1 | 1.000,555 | 1.000,555", 0.98),
        ("Thuế suất GTGT: 8 %", 0.98),
        ("Cộng tiền hàng: 1.000,555 đ", 0.99),
        ("Tiền thuế GTGT: 1.080,045 đ", 0.99),
        ("Tổng cộng tiền thanh toán: 1.080,60 VNĐ", 0.99),
    ]
    text = "\n".join(x[0] for x in lines)
    page = OcrPageResult(
        page_number=2,
        raw_text=text,
        text=text,
        char_count=len(text),
        confidence=0.985,
        has_text=True,
        lines=lines,
    )
    res = parse_invoice_ocr_results([page])

    assert res.field("seller_tax_id").raw_value == "0312.345.678"
    assert res.field("seller_tax_id").normalized_value == "0312345678"
    assert res.field("seller_tax_id").source_anchor["page_number"] == 2

    assert res.field("issue_date").raw_value == "Ngày 05 tháng 03 năm 2026"
    assert res.field("issue_date").normalized_value == "2026-03-05"
    assert res.field("currency").raw_value == "vnđ"
    assert res.field("currency").normalized_value == "VND"
    assert res.field("seller_name").normalized_value == "Công ty TNHH Thuế THTAX"
    assert res.field("seller_address").normalized_value == "123 Nguyễn Huệ, Quận 1, TP.HCM"
    assert res.field("buyer_address").normalized_value == "45 Lê Lợi, Hà Nội"
    assert res.field("vat_rate").normalized_value == "8%"

    assert res.field("net_total").raw_value == "1.000,555 đ"
    assert res.field("net_total").normalized_value == "1000.56"
    assert res.field("tax_total").normalized_value == "1080.05"
    assert res.field("gross_total").normalized_value == "1080.6"

    items = json.loads(res.field("line_items").normalized_value)
    assert len(items) == 1
    assert items[0]["name"] == "Tư vấn thuế điện tử"
    assert items[0]["amount"] == "1000.56"


def test_g4t27_null_empty_and_invalid_values_preserve_raw_without_crash():
    """G4T-27: Giá trị null/rỗng -> missing; ngày/MST sai định dạng -> needs_review và giữ raw_value."""
    from app.ocr_handler import OcrPageResult
    from app.ocr_invoice_parser import parse_invoice_ocr_results

    empty_page = OcrPageResult(page_number=1, raw_text="", text="", char_count=0, confidence=None, has_text=False, lines=[])
    res_empty = parse_invoice_ocr_results([empty_page])
    assert res_empty.field("seller_tax_id").field_status == "missing"
    assert res_empty.field("seller_tax_id").raw_value is None
    assert res_empty.field("seller_tax_id").normalized_value is None

    invalid_lines = [("Ngày lập: 30/02/2026", 0.99), ("Mã số thuế: 12345678", 0.99)]
    txt = "\n".join(x[0] for x in invalid_lines)
    bad_page = OcrPageResult(page_number=1, raw_text=txt, text=txt, char_count=len(txt), confidence=0.99, has_text=True, lines=invalid_lines)
    res_bad = parse_invoice_ocr_results([bad_page])

    assert res_bad.field("issue_date").raw_value == "30/02/2026"
    assert res_bad.field("issue_date").normalized_value is None
    assert res_bad.field("issue_date").field_status == "needs_review"

    assert res_bad.field("seller_tax_id").raw_value == "12345678"
    assert res_bad.field("seller_tax_id").normalized_value is None
    assert res_bad.field("seller_tax_id").field_status == "needs_review"
