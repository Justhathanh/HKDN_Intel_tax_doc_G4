"""Kiểm thử bóc tách trường hóa đơn OCR & ngưỡng tin cậy field-level 0.98 / 0.95 (G4T-96)."""
import json
import uuid
from types import SimpleNamespace
from pathlib import Path

import pytest
from sqlalchemy import select

from app import main, worker
from app.db import SessionLocal
from app.domain_models import DocumentValidation, ExtractedField, ExtractionRun
from app.extraction import extract_processor
from app.ocr_handler import OcrPageResult
from app.ocr_invoice_parser import parse_invoice_ocr_results, parse_invoice_pdf_text_results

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
    assert res.has_fields_needing_review is False, [(f.field_name, f.field_status, f.confidence, f.source_anchor) for f in res.fields if f.field_status in {"needs_review", "conflict"}]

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


def test_address_line_starting_with_so_does_not_conflict_invoice_number():
    from app.ocr_invoice_parser import _parse_line_stream

    lines = [
        ("Số: 0000123", 0.99),
        ("Địa chỉ: Số 12 Nguyễn Trãi, Quận 1, TP.HCM", 0.99),
        ("Đ/c: Số 5 đường Lê Lợi", 0.99),
    ]
    result = _parse_line_stream([(1, lines)], extraction_method="ocr")
    inv_num = result.field("invoice_number")
    assert inv_num is not None
    assert inv_num.raw_value == "0000123"
    assert inv_num.normalized_value == "0000123"
    assert inv_num.field_status == "present"


def test_tax_total_with_unparenthesized_vat_rate():
    from app.ocr_invoice_parser import _parse_line_stream

    result = _parse_line_stream([(1, [("Thuế GTGT 10%: 100.000", 0.99)])], extraction_method="ocr")
    tax = result.field("tax_total")
    vat = result.field("vat_rate")
    assert tax is not None and vat is not None
    assert tax.normalized_value == "100000"
    assert tax.field_status == "present"
    assert vat.normalized_value == "10%"
    assert vat.field_status == "present"

    result_rate_only = _parse_line_stream([(1, [("Thuế GTGT: 10%", 0.99)])], extraction_method="ocr")
    assert result_rate_only.field("tax_total").field_status == "missing"

    result_paren = _parse_line_stream([(1, [("Thuế GTGT (8%): 80.000", 0.99)])], extraction_method="ocr")
    assert result_paren.field("tax_total").normalized_value == "80000"
    assert result_paren.field("vat_rate").normalized_value == "8%"


def test_pr38_edge_cases_address_tax_and_signature_date():
    from app.ocr_invoice_parser import _parse_line_stream

    r_addr = _parse_line_stream(
        [
            (
                1,
                [
                    ("Mẫu số: 01, Ký hiệu: C24TAA, Số: 0000123", 0.99),
                    ("Địa chỉ: Số 12 Nguyễn Trãi, Quận 1, TP.HCM", 0.99),
                    ("Địa chỉ giao hàng: Số 20 đường ABC", 0.99),
                    ("Số 15 đường Lê Lợi, P. Bến Thành", 0.99),
                    ("Mã số: 0312345678", 0.99),
                    ("Hợp đồng số: 45", 0.99),
                    ("Số ĐT: 0901234567", 0.99),
                ],
            )
        ],
        extraction_method="ocr",
    )
    inv = r_addr.field("invoice_number")
    assert inv is not None and inv.normalized_value == "0000123" and inv.field_status == "present"
    r_comma = _parse_line_stream([(1, [("Ký hiệu: C24TAA, Số: 0000123, Ngày 10/12/2026", 0.99)])], extraction_method="ocr")
    assert r_comma.field("invoice_number").normalized_value == "0000123"

    for line, exp_vat, exp_tax, exp_tax_status in [
        ("Thuế GTGT 10%: 100.000", "10%", "100000", "present"),
        ("Thuế GTGT 8,5%: 85.000", "8.5%", "85000", "present"),
        ("Thuế GTGT (8%): 80.000 VNĐ", "8%", "80000", "present"),
        ("Thuế GTGT: 10% - 100.000", "10%", "100000", "present"),
        ("Thuế GTGT: 10% -100.000", "10%", "-100000", "present"),
        ("Thuế GTGT: 10% - -100.000", "10%", "-100000", "present"),
        ("Thuế GTGT: 10%", "10%", None, "missing"),
        ("Thuế GTGT: 10 %", "10%", None, "missing"),
        ("Thuế GTGT 10%: -", "10%", None, "missing"),
        ("Thuế GTGT: -100.000", None, "-100000", "present"),
    ]:
        r = _parse_line_stream([(1, [(line, 0.99)])], extraction_method="ocr")
        vr = r.field("vat_rate")
        tt = r.field("tax_total")
        assert vr.normalized_value == exp_vat, f"{line}: vat={vr.normalized_value}"
        assert tt.normalized_value == exp_tax and tt.field_status == exp_tax_status, f"{line}: tax={tt}"

    r_date = _parse_line_stream(
        [
            (
                1,
                [
                    ("Ký hiệu: 1C24TAA - Ngày 10 tháng 12 năm 2026", 0.99),
                    ("Ký ngày 11 tháng 12 năm 2026", 0.99),
                    ("Ngày ký: 12/12/2026", 0.99),
                    ("Chữ ký số - ngày 13/12/2026", 0.99),
                ],
            )
        ],
        extraction_method="ocr",
    )
    issue_d = r_date.field("issue_date")
    assert issue_d is not None and issue_d.normalized_value == "2026-12-10" and issue_d.field_status == "present"


def test_pdf_text_layer_vertical_table_extracts_names_items_vat_and_verified_totals():
    lines = [
        "Đơn vị bán hàng: CÔNG TY TNHH GIẢI PHÁP CÔNG NGHỆ MINH HỌA (DỮ LIỆU GIẢ LẬP)",
        "Mã số thuế: 9901234567",
        "Địa chỉ: Số 123 Đường Nguyễn Huệ",
        "Tên đơn vị mua hàng: CÔNG TY TNHH THƯƠNG MẠI MẪU A (DỮ LIỆU GIẢ LẬP)",
        "Mã số thuế: 9901111222",
        "Địa chỉ: Địa chỉ giả lập, TP. Hồ Chí Minh",
        "STT", "Tên hàng hóa, dịch vụ", "ĐVT", "SL", "Đơn giá",
        "Thành tiền", "chưa thuế", "Thuế", "suất", "Tiền thuế", "GTGT",
        "Tổng tiền", "thanh toán",
        "1", "Thiết bị máy chủ lưu trữ chuyên dụng", "NAS", "Bộ",
        "5", "14.900.000", "74.500.000", "8%", "5.960.000", "80.460.000",
        "2", "Dịch vụ tư vấn giải pháp chuyển đổi số", "doanh nghiệp", "Gói",
        "3", "8.900.000", "26.700.000", "8%", "2.136.000", "28.836.000",
        "3", "Dịch vụ lưu trữ và sao lưu dữ liệu đám", "mây", "Tháng",
        "1", "2.500.000", "2.500.000", "8%", "200.000", "2.700.000",
        "103.700.000", "8.296.000", "111.996.000",
        "Số tiền viết bằng chữ: Một trăm mười một triệu chín trăm chín mươi sáu nghìn đồng.",
    ]
    page = SimpleNamespace(page_number=1, has_text_layer=True, text="\n".join(lines))
    result = parse_invoice_pdf_text_results([page])
    values = {field.field_name: field for field in result.fields}

    assert values["seller_name"].field_status == "present"
    assert values["seller_name"].normalized_value == "CÔNG TY TNHH GIẢI PHÁP CÔNG NGHỆ MINH HỌA (DỮ LIỆU GIẢ LẬP)"
    assert values["buyer_name"].field_status == "present"
    assert values["buyer_name"].normalized_value == "CÔNG TY TNHH THƯƠNG MẠI MẪU A (DỮ LIỆU GIẢ LẬP)"
    assert values["vat_rate"].normalized_value == "8%"
    items = json.loads(values["line_items"].normalized_value)
    assert len(items) == 3
    assert items[0] == {
        "line_no": "1", "name": "Thiết bị máy chủ lưu trữ chuyên dụng NAS",
        "unit": "Bộ", "quantity": "5", "unit_price": "14900000", "amount": "74500000",
    }
    assert values["net_total"].normalized_value == "103700000"
    assert values["tax_total"].normalized_value == "8296000"
    assert values["gross_total"].normalized_value == "111996000"
    assert values["seller_name"].field_status != "conflict"
    assert next(x for x in result.findings if x["rule_code"] == "totals_consistent")["status"] == "passed"


def test_pdf_text_layer_flattened_pipe_cells_extract_complete_invoice():
    """PDF text-layer có thể trả cả trang thành một dòng với pipe phân tách các cell."""
    text = " | ".join([
        "Số hóa đơn: 50200042",
        "Ngày lập: 22/09/2026",
        "Đơn vị bán hàng: CÔNG TY TNHH PHẦN MỀM MẪU THTAX",
        "Mã số thuế: 9903456789",
        "Địa chỉ: Đà Nẵng",
        "Tên đơn vị mua hàng: CÔNG TY TNHH THƯƠNG MẠI MẪU A (DỮ LIỆU GIẢ LẬP)",
        "Mã số thuế: 9901111222",
        "Địa chỉ: TP. Hồ Chí Minh",
        "1", "Tư vấn chuyển đổi số", "Gói", "3", "7.200.000",
        "21.600.000", "10%", "2.160.000", "23.760.000",
        "2", "Bảo trì hạ tầng mạng", "Lần", "1", "3.500.000",
        "3.500.000", "10%", "350.000", "3.850.000",
        "25.100.000", "2.510.000", "27.610.000",
    ])
    page = SimpleNamespace(page_number=1, has_text_layer=True, text=text)
    result = parse_invoice_pdf_text_results([page])
    values = {field.field_name: field for field in result.fields}

    assert values["seller_name"].normalized_value == "CÔNG TY TNHH PHẦN MỀM MẪU THTAX"
    assert values["buyer_name"].normalized_value == "CÔNG TY TNHH THƯƠNG MẠI MẪU A (DỮ LIỆU GIẢ LẬP)"
    assert values["invoice_number"].normalized_value == "50200042"
    assert values["issue_date"].normalized_value == "2026-09-22"
    assert values["vat_rate"].normalized_value == "10%"
    assert len(json.loads(values["line_items"].normalized_value)) == 2
    assert values["net_total"].normalized_value == "25100000"
    assert values["tax_total"].normalized_value == "2510000"
    assert values["gross_total"].normalized_value == "27610000"
    assert next(x for x in result.findings if x["rule_code"] == "totals_consistent")["status"] == "passed"



def test_pdf_text_layer_six_cell_sales_invoice_extracts_party_names_items_and_verified_gross():
    """Dataset sales invoice: issuer/recipient labels and six-cell vertical table."""
    lines = [
        "HÓA ĐƠN BÁN HÀNG",
        "Ngày 08 tháng 11 năm 2026 | Số tham chiếu: 2C26TAA - 00100042",
        "Đơn vị phát hành / Người bán: CÔNG TY TNHH GIẢI PHÁP CÔNG NGHỆ MINH HỌA",
        "Mã số thuế: 9901234567",
        "Địa chỉ: Số 123 Đường Nguyễn Huệ",
        "Đơn vị nhận / Người nộp / Người mua: CÔNG TY TNHH THƯƠNG MẠI MẪU A",
        "Mã số thuế: 9901111222",
        "Địa chỉ: TP. Hồ Chí Minh",
        "STT", "Nội dung hàng hóa, dịch vụ", "ĐVT", "SL",
        "Đơn giá / Mức thu", "Thành tiền",
        "1", "Bản quyền phần mềm quản lý hóa đơn điện tử", "(12 tháng)",
        "Năm", "2", "3.400.000", "6.800.000",
        "2", "Dịch vụ bảo trì hệ thống hạ tầng mạng nội bộ",
        "Lần", "4", "4.000.000", "16.000.000",
        "22.800.000",
        "Số tiền viết bằng chữ: Hai mươi hai triệu tám trăm nghìn đồng.",
    ]
    page = SimpleNamespace(page_number=1, has_text_layer=True, text="\n".join(lines))
    result = parse_invoice_pdf_text_results([page])
    values = {field.field_name: field for field in result.fields}

    assert values["seller_name"].normalized_value == "CÔNG TY TNHH GIẢI PHÁP CÔNG NGHỆ MINH HỌA"
    assert values["buyer_name"].normalized_value == "CÔNG TY TNHH THƯƠNG MẠI MẪU A"
    assert values["seller_tax_id"].normalized_value == "9901234567"
    assert values["buyer_tax_id"].normalized_value == "9901111222"
    items = json.loads(values["line_items"].normalized_value)
    assert len(items) == 2
    assert items[0]["name"] == "Bản quyền phần mềm quản lý hóa đơn điện tử (12 tháng)"
    assert items[0]["quantity"] == "2"
    assert items[0]["amount"] == "6800000"
    assert items[1]["amount"] == "16000000"
    assert values["gross_total"].normalized_value == "22800000"
    assert values["gross_total"].field_status == "present"
    # The source only says "Số tham chiếu"; never silently treat it as invoice_number.
    assert values["invoice_number"].field_status == "missing"
    assert values["net_total"].field_status == "missing"
    assert values["tax_total"].field_status == "missing"
