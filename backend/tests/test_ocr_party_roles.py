from types import SimpleNamespace

from app.ocr_invoice_parser import parse_invoice_pdf_text_results


def test_pdf_text_parser_keeps_buyer_and_recipient_as_distinct_parties():
    page = SimpleNamespace(
        page_number=1,
        has_text_layer=True,
        text="""Đơn vị bán hàng: CONG TY BAN
Mã số thuế: 0101234567
Địa chỉ: Ha Noi
Tên đơn vị mua hàng: CONG TY MUA
Mã số thuế: 9901111222
Địa chỉ: Ho Chi Minh
Đơn vị nhận hàng: KHO NHAN
Mã số thuế: 9909999888
Địa chỉ: Thu Duc
Số hóa đơn: 00000123
Ngày lập: 20/12/2026
Tổng cộng tiền thanh toán: 1.080""",
    )

    result = parse_invoice_pdf_text_results([page])
    assert result.field("seller_name").normalized_value == "CONG TY BAN"
    assert result.field("seller_tax_id").normalized_value == "0101234567"
    assert result.field("buyer_name").normalized_value == "CONG TY MUA"
    assert result.field("buyer_tax_id").normalized_value == "9901111222"
    assert result.field("recipient_name").normalized_value == "KHO NHAN"
    assert result.field("recipient_tax_id").normalized_value == "9909999888"


def test_extended_dataset_issuer_recipient_header_maps_recipient_to_buyer():
    page = SimpleNamespace(
        page_number=1,
        has_text_layer=True,
        text="""Đơn vị phát hành / Người bán: CONG TY PHAT HANH
Mã số thuế: 0101234567
Địa chỉ: Ha Noi
Đơn vị nhận / Người nộp / Người mua: CONG TY NHAN HOA DON
Mã số thuế: 9901111222
Địa chỉ: Ho Chi Minh
Số hóa đơn: 00000999
Ngày lập: 20/12/2026
Tổng cộng tiền thanh toán: 1.080""",
    )

    result = parse_invoice_pdf_text_results([page])
    assert result.field("seller_name").normalized_value == "CONG TY PHAT HANH"
    assert result.field("seller_tax_id").normalized_value == "0101234567"
    assert result.field("recipient_name").normalized_value == "CONG TY NHAN HOA DON"
    assert result.field("recipient_tax_id").normalized_value == "9901111222"
    assert result.field("buyer_name").normalized_value == "CONG TY NHAN HOA DON"
    assert result.field("buyer_tax_id").normalized_value == "9901111222"
