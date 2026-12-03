"""Bộ xử lý thật cho job `extract` của worker (G4T-61, G4T-46, G4T-90).

- XML hóa đơn: parse bằng `xml_parser.parse_invoice_xml`, lưu kết quả vào `extraction_runs`,
  `extracted_fields` và `document_validations`, gắn `document_id` + `job_id`.
- PDF (G4T-62 + G4T-90): đọc lớp chữ theo từng trang (`extraction_method='pdf_text'`). Trang không có chữ
  (scan) được render trong RAM và chạy OCR (`extraction_method='ocr'`, giữ nguyên `page_number`).
- Ảnh JPG/PNG (G4T-90): chạy OCR qua `ocr_handler.run_ocr_on_image_bytes` (`extraction_method='ocr'`).
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session, object_session

from .domain_models import DocumentValidation, ExtractedField, ExtractionRun, TaxEntity
from .jobs import JobError
from .models import Client, Document, ProcessingJob
from .ocr_handler import (
    LOW_CONFIDENCE_THRESHOLD,
    OCR_ENGINE_NAME,
    OCR_ENGINE_VERSION,
    OcrBackendFn,
    OcrError,
    OcrPageResult,
    default_ocr_backend,
    is_ocr_available,
    render_pdf_pages_to_png,
    run_ocr_on_image_bytes,
)
from .pdf_text import EXTRACTOR_NAME as PDF_EXTRACTOR, EXTRACTOR_VERSION as PDF_VERSION
from .pdf_text import PdfTextError, PdfTextResult, extract_pdf_text
from .xml_parser import PARSER_NAME, PARSER_VERSION, XmlParseError, XmlParseResult, parse_invoice_xml

XML_MIME = "application/xml"
PDF_MIME = "application/pdf"
IMAGE_MIMES = frozenset({"image/jpeg", "image/jpg", "image/png"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _client_tax_id(db: Session, document: Document) -> str:
    entity_id = getattr(document, "entity_id", None)
    if entity_id:
        entity = db.get(TaxEntity, entity_id)
        if entity is not None:
            return entity.tax_id
    client = db.get(Client, document.client_id)
    return client.tax_id if client else ""


def _decimal(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def document_findings(result: XmlParseResult) -> list[dict]:
    by_name = {f.field_name: f for f in result.fields}
    findings = [
        {"rule_code": "required_fields_present",
         "status": "passed" if not result.schema_check.missing_required else "failed",
         "details": {"missing": result.schema_check.missing_required}},
        {"rule_code": "no_field_conflicts",
         "status": "passed" if not result.schema_check.conflicts else "failed",
         "details": {"conflicts": result.schema_check.conflicts}},
    ]

    net, tax, gross = (_decimal(by_name[n].normalized_value) for n in ("net_total", "tax_total", "gross_total"))
    if None in (net, tax, gross):
        findings.append({"rule_code": "totals_consistent", "status": "skipped",
                         "details": {"reason": "thiếu tổng tiền hoặc thuế; không suy ra giá trị thiếu (EXT 06)"}})
    else:
        findings.append({"rule_code": "totals_consistent", "status": "passed" if net + tax == gross else "failed",
                         "details": {"net_total": str(net), "tax_total": str(tax), "gross_total": str(gross)}})

    rows = [f for f in result.fields if f.field_name.startswith("tax_breakdown[") and f.field_name.endswith(".tax_amount")]
    amounts = [_decimal(f.normalized_value) for f in rows]
    if not rows or tax is None or None in amounts:
        findings.append({"rule_code": "tax_breakdown_consistent", "status": "skipped",
                         "details": {"reason": "không có bảng thuế suất đầy đủ hoặc thiếu tổng thuế"}})
    else:
        total = sum(amounts, Decimal(0))
        findings.append({"rule_code": "tax_breakdown_consistent", "status": "passed" if total == tax else "failed",
                         "details": {"sum_breakdown": str(total), "tax_total": str(tax)}})

    issued, related = by_name["issue_date"].normalized_value, by_name["related_invoice_date"].normalized_value
    if issued is None or related is None:
        findings.append({"rule_code": "related_invoice_date_not_after_issue", "status": "skipped",
                         "details": {"reason": "không có tham chiếu hóa đơn liên quan hoặc thiếu ngày"}})
    else:
        findings.append({"rule_code": "related_invoice_date_not_after_issue",
                         "status": "passed" if related <= issued else "failed",
                         "details": {"issue_date": issued, "related_invoice_date": related}})

    direction = by_name["direction"]
    findings.append({"rule_code": "direction_determined",
                     "status": "passed" if direction.field_status == "present" else "failed",
                     "details": {"direction": direction.normalized_value}})
    return findings


def save_xml_result(db: Session, job: ProcessingJob, document: Document, result: XmlParseResult) -> ExtractionRun:
    run = ExtractionRun(client_id=document.client_id, document_id=document.id, job_id=job.id,
                        extractor_name=PARSER_NAME, extractor_version=PARSER_VERSION, status="succeeded",
                        finished_at=_now(),
                        metadata_json={"mapping_version": result.mapping_version,
                                       "schema_passed": result.schema_check.passed})
    db.add(run)
    db.flush()
    for field in result.fields:
        db.add(ExtractedField(
            extraction_run_id=run.id, field_name=field.field_name, raw_value=field.raw_value,
            normalized_value=field.normalized_value, field_status=field.field_status,
            extraction_method=field.extraction_method,
            confidence=None,
            source_anchor={"xml_path": field.xml_path} if field.xml_path else None))
    for finding in document_findings(result):
        db.add(DocumentValidation(document_id=document.id, validation_scope="whole_document",
                                  rule_code=finding["rule_code"], status=finding["status"],
                                  details={**finding["details"], "extraction_run_id": run.id, "job_id": job.id}))
    db.flush()
    return run


def save_pdf_text_result(
    db: Session,
    job: ProcessingJob,
    document: Document,
    result: PdfTextResult,
    ocr_results: dict[int, OcrPageResult] | None = None,
) -> ExtractionRun:
    """Lưu chữ từng trang (kết hợp text-layer và OCR cho trang scan), gắn document_id + job_id."""
    ocr_results = ocr_results or {}
    unreadable_pages: list[int] = []
    low_conf_pages: list[int] = []

    for page in result.pages:
        if page.has_text_layer:
            continue
        ocr_page = ocr_results.get(page.page_number)
        if ocr_page is None or not ocr_page.has_text:
            unreadable_pages.append(page.page_number)
        elif ocr_page.confidence is not None and ocr_page.confidence < LOW_CONFIDENCE_THRESHOLD:
            low_conf_pages.append(page.page_number)

    if not ocr_results:
        run_status = "succeeded" if result.outcome == "parsed" else "needs_ocr"
        outcome = result.outcome
    elif len(unreadable_pages) == result.page_count:
        run_status = "failed"
        outcome = "unreadable"
    elif unreadable_pages or low_conf_pages:
        run_status = "needs_review"
        outcome = "partial_ocr"
    else:
        run_status = "succeeded"
        outcome = "parsed"

    extractor_name = f"{PDF_EXTRACTOR}+{OCR_ENGINE_NAME}" if ocr_results else PDF_EXTRACTOR
    run = ExtractionRun(
        client_id=document.client_id, document_id=document.id, job_id=job.id,
        extractor_name=extractor_name, extractor_version=PDF_VERSION,
        status=run_status,
        finished_at=_now(),
        metadata_json={
            "outcome": outcome,
            "page_count": result.page_count,
            "text_pages": result.text_pages,
            "ocr_pages": result.ocr_pages,
            "unreadable_pages": unreadable_pages,
            "low_confidence_pages": low_conf_pages,
        },
    )
    db.add(run)
    db.flush()

    for page in result.pages:
        if page.has_text_layer:
            db.add(ExtractedField(
                extraction_run_id=run.id, field_name="page_text",
                raw_value=page.raw_text, normalized_value=page.text,
                field_status="present", extraction_method="pdf_text", confidence=None,
                source_anchor={"page_number": page.page_number, "char_count": page.char_count, "needs_ocr": False},
            ))
        elif page.page_number in ocr_results:
            ocr_page = ocr_results[page.page_number]
            extracted_ok = ocr_page.has_text
            db.add(ExtractedField(
                extraction_run_id=run.id, field_name="page_text",
                raw_value=ocr_page.raw_text if extracted_ok else None,
                normalized_value=ocr_page.text if extracted_ok else None,
                field_status="present" if extracted_ok else "missing",
                extraction_method="ocr",
                confidence=ocr_page.confidence,
                source_anchor={
                    "page_number": page.page_number,
                    "char_count": ocr_page.char_count,
                    "needs_ocr": True,
                    "reason": ocr_page.reason,
                },
            ))
        else:
            db.add(ExtractedField(
                extraction_run_id=run.id, field_name="page_text",
                raw_value=None, normalized_value=None,
                field_status="missing", extraction_method="pdf_text", confidence=None,
                source_anchor={
                    "page_number": page.page_number,
                    "char_count": page.char_count,
                    "needs_ocr": True,
                    "reason": page.reason,
                },
            ))

    db.add(DocumentValidation(
        document_id=document.id, validation_scope="whole_document", rule_code="pdf_text_layer_available",
        status="passed" if (not unreadable_pages and not low_conf_pages) else "failed",
        details={
            "page_count": result.page_count,
            "ocr_pages": result.ocr_pages,
            "unreadable_pages": unreadable_pages,
            "low_confidence_pages": low_conf_pages,
            "extraction_run_id": run.id,
            "job_id": job.id,
        },
    ))
    db.flush()

    if ocr_results and len(unreadable_pages) == result.page_count:
        raise JobError("parser_error")
    return run


def _process_pdf(
    db: Session,
    job: ProcessingJob,
    document: Document,
    data: bytes,
    ocr_backend: OcrBackendFn | None = None,
) -> str:
    try:
        result = extract_pdf_text(data)
    except PdfTextError as err:
        db.add(ExtractionRun(client_id=document.client_id, document_id=document.id, job_id=job.id,
                             extractor_name=PDF_EXTRACTOR, extractor_version=PDF_VERSION, status="failed",
                             finished_at=_now(), error_code=err.code))
        db.flush()
        raise JobError(err.code) from err

    active_backend = ocr_backend or (default_ocr_backend if is_ocr_available() else None)
    ocr_results: dict[int, OcrPageResult] = {}
    if result.ocr_pages and active_backend is not None:
        try:
            rendered_pages = render_pdf_pages_to_png(data, result.ocr_pages)
            for page_no in result.ocr_pages:
                ocr_results[page_no] = run_ocr_on_image_bytes(
                    rendered_pages[page_no], page_number=page_no, backend=active_backend
                )
        except OcrError as err:
            db.add(ExtractionRun(client_id=document.client_id, document_id=document.id, job_id=job.id,
                                 extractor_name=f"{PDF_EXTRACTOR}+{OCR_ENGINE_NAME}", extractor_version=PDF_VERSION,
                                 status="failed", finished_at=_now(), error_code=err.code))
            db.flush()
            raise JobError(err.code) from err

    save_pdf_text_result(db, job, document, result, ocr_results=ocr_results)
    if ocr_results:
        return f"{PDF_EXTRACTOR}+{OCR_ENGINE_NAME} {PDF_VERSION}"
    return f"{PDF_EXTRACTOR} {PDF_VERSION}"


def _process_image(
    db: Session,
    job: ProcessingJob,
    document: Document,
    data: bytes,
    ocr_backend: OcrBackendFn | None = None,
) -> str:
    active_backend = ocr_backend or (default_ocr_backend if is_ocr_available() else None)
    if active_backend is None:
        raise JobError("unsupported_document")

    try:
        ocr_page = run_ocr_on_image_bytes(data, page_number=1, backend=active_backend)
    except OcrError as err:
        db.add(ExtractionRun(client_id=document.client_id, document_id=document.id, job_id=job.id,
                             extractor_name=OCR_ENGINE_NAME, extractor_version=OCR_ENGINE_VERSION, status="failed",
                             finished_at=_now(), error_code=err.code))
        db.flush()
        raise JobError(err.code) from err

    if not ocr_page.has_text:
        db.add(ExtractionRun(client_id=document.client_id, document_id=document.id, job_id=job.id,
                             extractor_name=OCR_ENGINE_NAME, extractor_version=OCR_ENGINE_VERSION, status="failed",
                             finished_at=_now(), error_code="parser_error"))
        db.flush()
        raise JobError("parser_error")

    needs_review = ocr_page.confidence is not None and ocr_page.confidence < LOW_CONFIDENCE_THRESHOLD
    run = ExtractionRun(
        client_id=document.client_id, document_id=document.id, job_id=job.id,
        extractor_name=OCR_ENGINE_NAME, extractor_version=OCR_ENGINE_VERSION,
        status="needs_review" if needs_review else "succeeded",
        finished_at=_now(),
        metadata_json={"page_count": 1, "ocr_pages": [1], "needs_review": needs_review},
    )
    db.add(run)
    db.flush()
    db.add(ExtractedField(
        extraction_run_id=run.id, field_name="page_text",
        raw_value=ocr_page.raw_text, normalized_value=ocr_page.text,
        field_status="present", extraction_method="ocr", confidence=ocr_page.confidence,
        source_anchor={"page_number": 1, "char_count": ocr_page.char_count, "reason": ocr_page.reason},
    ))
    db.add(DocumentValidation(
        document_id=document.id, validation_scope="whole_document", rule_code="ocr_text_extracted",
        status="failed" if needs_review else "passed",
        details={"page_count": 1, "confidence": ocr_page.confidence, "extraction_run_id": run.id, "job_id": job.id},
    ))
    db.flush()
    return f"{OCR_ENGINE_NAME} {OCR_ENGINE_VERSION}"


def extract_processor(
    job: ProcessingJob,
    data: bytes,
    ocr_backend: OcrBackendFn | None = None,
) -> str:
    """Bộ xử lý mặc định của worker. Trả phiên bản bộ xử lý; lỗi thì ném JobError với mã an toàn."""
    db = object_session(job)
    document = db.get(Document, job.document_id)
    if document is None:
        raise JobError("original_missing")

    if document.mime_type == PDF_MIME:
        return _process_pdf(db, job, document, data, ocr_backend=ocr_backend)

    if document.mime_type in IMAGE_MIMES:
        return _process_image(db, job, document, data, ocr_backend=ocr_backend)

    if document.mime_type != XML_MIME:
        raise JobError("unsupported_document")

    try:
        result = parse_invoice_xml(data, _client_tax_id(db, document), document_id=document.id, job_id=job.id)
    except XmlParseError as err:
        db.add(ExtractionRun(client_id=document.client_id, document_id=document.id, job_id=job.id,
                             extractor_name=PARSER_NAME, extractor_version=PARSER_VERSION, status="failed",
                             finished_at=_now(), error_code=err.code))
        db.flush()
        raise JobError(err.code) from err

    save_xml_result(db, job, document, result)
    return f"{PARSER_NAME} {PARSER_VERSION}"
    