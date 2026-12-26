from pathlib import Path

from app.classification import ClassificationStatus, DocumentType, classify_text
from app.field_validation import validate_fields
from app.ocr_invoice_parser import parse_invoice_pdf_text_results
from app.pdf_text import extract_pdf_text

PDF_FIXTURES = Path(__file__).parent / "fixtures" / "pdf"


def test_tax_payment_receipt_nsnn_pdf_classify_parse_and_validate():
    pdf = extract_pdf_text((PDF_FIXTURES / "tax_payment_receipt_nsnn.pdf").read_bytes())
    cls = classify_text("\n".join(p.text for p in pdf.pages))
    assert cls.document_type == DocumentType.TAX_PAYMENT_RECEIPT
    assert cls.classification_status == ClassificationStatus.CLASSIFIED
    assert cls.allow_extraction is True

    parsed = parse_invoice_pdf_text_results(pdf.pages)
    fields = {f.field_name: f for f in parsed.fields}
    assert parsed.document_type == "state_budget_payment"
    assert fields["reference_code"].normalized_value == "GNT-2026-GIẢ LẬP-01"
    assert fields["reference_code"].field_status == "present"
    assert fields["invoice_form"].normalized_value == "C1-02/NS"
    assert fields["buyer_tax_id"].normalized_value == "0109988776"
    assert fields["gross_total"].normalized_value == "4500000"
    assert fields["gross_total"].field_status == "present"

    checks = validate_fields(parsed.fields, document_type=parsed.document_type)
    assert not [c for c in checks if c.status == "failed"]


def test_non_tax_contract_pdf_classify_and_blocks_extraction():
    pdf = extract_pdf_text((PDF_FIXTURES / "non_tax_contract.pdf").read_bytes())
    cls = classify_text("\n".join(p.text for p in pdf.pages))
    assert cls.document_type == DocumentType.UNKNOWN
    assert cls.classification_status == ClassificationStatus.NEEDS_REVIEW
    assert cls.allow_extraction is False

    parsed = parse_invoice_pdf_text_results(pdf.pages)
    assert parsed.document_type == "unknown"
    finding = next(x for x in parsed.findings if x["rule_code"] == "document_type_identified")
    assert finding["status"] == "failed"
    assert finding["details"]["blocking"] is True
    checks = validate_fields(parsed.fields, document_type=parsed.document_type)
    assert not [c for c in checks if c.rule_code == "required_present" and c.status == "failed"]


def test_mixed_documents_multi_page_pdf_flagged_as_mixed():
    pdf = extract_pdf_text((PDF_FIXTURES / "mixed_documents_multi_page.pdf").read_bytes())
    cls = classify_text("\n".join(p.text for p in pdf.pages))
    assert cls.document_type == DocumentType.MIXED
    assert cls.classification_status == ClassificationStatus.NEEDS_REVIEW
    assert cls.allow_extraction is False

    parsed = parse_invoice_pdf_text_results(pdf.pages)
    assert parsed.document_type == "MIXED"
    finding = next(x for x in parsed.findings if x["rule_code"] == "document_type_identified")
    assert finding["status"] == "failed"
    assert finding["details"]["blocking"] is True
    checks = validate_fields(parsed.fields, document_type=parsed.document_type)
    assert not [c for c in checks if c.rule_code == "required_present" and c.status == "failed"]
