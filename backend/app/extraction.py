"""Bộ xử lý thật cho job `extract` của worker (G4T-61, G4T-46, G4T-90).

Sửa nhận xét P0 của trưởng nhóm "worker báo thành công giả": trước đây bộ xử lý mặc định chỉ đọc bản gốc
rồi báo SUCCEEDED mà không trích xuất gì. Nay:

- XML hóa đơn: parse bằng `xml_parser.parse_invoice_xml`, lưu kết quả vào `extraction_runs`,
  `extracted_fields` (lớp đánh giá theo TRƯỜNG) và `document_validations` (lớp đánh giá theo CẢ TÀI LIỆU),
  tất cả gắn `document_id` + `job_id`. Chỉ khi đó job mới SUCCEEDED.
- XML không parse được: job lỗi với mã cố định (xml_*), không thử lại, vào `dead_letter`; vẫn lưu một
  `extraction_runs` trạng thái failed để truy vết.
- PDF (G4T-62 + G4T-90): đọc lớp chữ theo từng trang, mỗi trang một `extracted_fields` (`page_text`,
  `extraction_method='pdf_text'`, neo `page_number`). Khi bật OCR (`OCR_ENABLED=1` hoặc truyền `ocr_backend`),
  các trang không có chữ được render trong RAM và chạy OCR (`extraction_method='ocr'`); khi chưa bật OCR,
  run giữ trạng thái `needs_ocr`, không lưu chuỗi rỗng như thể đã đọc được.
- Ảnh JPG/PNG (G4T-90): khi bật OCR thì chạy qua `ocr_handler.run_ocr_on_image_bytes`; khi chưa bật OCR thì
  báo lỗi `unsupported_document`, KHÔNG báo thành công giả.

Hàm dùng chung session của worker (lấy qua `object_session(job)`), nên kết quả và trạng thái job được
commit cùng một transaction: không có job SUCCEEDED mà thiếu kết quả, hoặc ngược lại.
"""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from .domain_models import DocumentValidation, ExtractedField, ExtractionRun, TaxEntity
from .ownership import assert_document_ownership
from .field_validation import save_field_validations
from .jobs import JobError
from .models import Client, Document, ProcessingJob, Submission
from .ocr_handler import (
    OCR_ENGINE_NAME,
    OCR_ENGINE_VERSION,
    OcrBackendFn,
    OcrError,
    OcrPageResult,
    default_ocr_backend,
    is_ocr_enabled,
    low_confidence_threshold,
    ocr_pdf_pages,
    run_ocr_on_image_bytes,
)
from .ocr_invoice_parser import parse_invoice_ocr_results, parse_invoice_pdf_text_results
from .ocr_preprocessing import SUPPORTED_IMAGE_MIMES
from .pdf_text import EXTRACTOR_NAME as PDF_EXTRACTOR, EXTRACTOR_VERSION as PDF_VERSION
from .pdf_text import PdfTextError, PdfTextResult, extract_pdf_text
from .xml_parser import PARSER_NAME, PARSER_VERSION, XmlParseError, XmlParseResult, parse_invoice_xml
from .classification import classify_text
from .document_validation import document_findings, not_checked_finding  # G4T-30; giữ tên cũ cho test/script

XML_MIME = "application/xml"
PDF_MIME = "application/pdf"
IMAGE_MIMES = SUPPORTED_IMAGE_MIMES
INVOICE_DOCUMENT_TYPES = frozenset({
    "tax_invoice",
    "sales_invoice",
    "adjustment_invoice",
    "replacement_invoice",
})


def _requires_invoice_ownership(document_type: str | None) -> bool:
    """Apply TaxEntity ownership checks only to documents classified as invoices."""
    return document_type in INVOICE_DOCUMENT_TYPES




def _classification_metadata(classification: dict, parser_type: str) -> dict:
    """Never display or authorize a mixed document as a single recognized type."""
    if parser_type == "MIXED":
        return {**classification, "document_type": "MIXED", "classification_status": "needs_review",
                "confidence": min(float(classification.get("confidence", 0.3)), 0.3),
                "reason": "Multiple document types detected by structured parser", "target_state": "needs_review",
                "allow_extraction": False}
    if parser_type != classification.get("document_type"):
        return {**classification, "document_type": parser_type, "classification_status": "needs_review",
                "confidence": min(float(classification.get("confidence", 0.0)), 0.5),
                "reason": "Classifier and structured extraction disagree; confirm document type",
                "target_state": "needs_review", "allow_extraction": False}
    return classification


def _mark_requester_rejection(db: Session, document: Document, reason: str) -> None:
    """Keep the upload visible to its Requester while preventing downstream review routing."""
    document.triage_decision = "IRRELEVANT"
    document.triage_reason = reason
    document.triage_by = "service:worker"
    document.triage_at = _now()
    document.review_queue = None
    document.review_status = None
    for submission in db.scalars(
        select(Submission).where(Submission.document_id == document.id)
    ).all():
        submission.outcome = "rejected"
        submission.reason = reason
    db.flush()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _client_tax_id(db: Session, document: Document) -> str:
    """MST dùng để xác định hướng hóa đơn: pháp nhân của tài liệu nếu có, không thì MST khách hàng."""
    entity_id = getattr(document, "entity_id", None)
    if entity_id:
        entity = db.get(TaxEntity, entity_id)
        if entity is not None:
            return entity.tax_id
    client = db.get(Client, document.client_id)
    return client.tax_id if client else ""


def save_xml_result(db: Session, job: ProcessingJob, document: Document, result: XmlParseResult) -> ExtractionRun:
    form = result.field("invoice_form")
    document_type = {"1": "tax_invoice", "2": "sales_invoice"}.get(form.normalized_value if form else None, "unknown")
    run = ExtractionRun(client_id=document.client_id, document_id=document.id, job_id=job.id,
                        extractor_name=PARSER_NAME, extractor_version=PARSER_VERSION, status="succeeded",
                        finished_at=_now(),
                        metadata_json={"mapping_version": result.mapping_version,
                                       "schema_passed": result.schema_check.passed, "document_type": document_type})
    db.add(run)
    db.flush()
    for field in result.fields:
        db.add(ExtractedField(
            extraction_run_id=run.id, field_name=field.field_name, raw_value=field.raw_value,
            normalized_value=field.normalized_value, field_status=field.field_status,
            extraction_method=field.extraction_method,
            # XML đọc theo quy tắc cố định, không có điểm tin cậy kiểu mô hình (DAT 03: "confidence if available")
            confidence=None,
            source_anchor={"xml_path": field.xml_path} if field.xml_path else None))
    for finding in document_findings(result):
        db.add(DocumentValidation(document_id=document.id, validation_scope="whole_document",
                                  rule_code=finding["rule_code"], status=finding["status"],
                                  details={**finding["details"], "extraction_run_id": run.id, "job_id": job.id}))
    db.flush()
    return run


def _combined_pdf_ocr_pages(result: PdfTextResult, ocr_results: dict[int, OcrPageResult]) -> list[OcrPageResult]:
    pages = []
    for page in result.pages:
        if page.has_text_layer:
            pages.append(OcrPageResult(page.page_number, page.raw_text, page.text, page.char_count, None, True))
        elif page.page_number in ocr_results:
            pages.append(ocr_results[page.page_number])
    return pages


def save_pdf_text_result(
    db: Session,
    job: ProcessingJob,
    document: Document,
    result: PdfTextResult,
    ocr_results: dict[int, OcrPageResult] | None = None,
) -> ExtractionRun:
    """Lưu chữ từng trang. Gắn document_id + job_id qua extraction_run; page_number nằm trong source_anchor."""
    ocr_results = ocr_results or {}
    threshold = low_confidence_threshold()
    unreadable_pages: list[int] = []
    low_conf_pages: list[int] = []

    for page in result.pages:
        if page.has_text_layer:
            continue
        ocr_page = ocr_results.get(page.page_number)
        if ocr_page is None or not ocr_page.has_text:
            unreadable_pages.append(page.page_number)
        elif ocr_page.confidence is not None and ocr_page.confidence < threshold:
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
                # Trang cần OCR: không có giá trị, KHÔNG phải chuỗi rỗng "đọc được".
                field_status="present" if extracted_ok else "missing",
                extraction_method="ocr", confidence=ocr_page.confidence,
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
                # Trang cần OCR: không có giá trị, KHÔNG phải chuỗi rỗng "đọc được".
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
    # Trích xuất canonical tax fields từ PDF text-layer (khi không dùng OCR) hoặc từ OCR pages
    structured_parse = None
    if ocr_results and len(unreadable_pages) < result.page_count:
        ordered_ocr = _combined_pdf_ocr_pages(result, ocr_results)
        structured_parse = parse_invoice_ocr_results(ordered_ocr)
    elif not ocr_results and any(p.has_text_layer for p in result.pages):
        structured_parse = parse_invoice_pdf_text_results(result.pages)

    cls_chunks: list[str] = []
    for page in result.pages:
        if page.has_text_layer and page.text:
            cls_chunks.append(page.text)
        elif page.page_number in ocr_results and ocr_results[page.page_number].has_text:
            cls_chunks.append(ocr_results[page.page_number].text)
    if cls_chunks:
        run.metadata_json = {
            **(run.metadata_json or {}),
            "classification": classify_text("\n".join(cls_chunks)).to_dict(),
        }

    if structured_parse is not None:
        run.metadata_json = {
            **(run.metadata_json or {}),
            "document_type": structured_parse.document_type,
            "classification": _classification_metadata((run.metadata_json or {}).get("classification", {}), structured_parse.document_type),
        }
        if structured_parse.document_type in {"unknown", "MIXED"}:
            run.status = "needs_review"

        # G4T-30: persist all PDF whole-document validation findings.
        for finding in structured_parse.findings:
            db.add(DocumentValidation(
                document_id=document.id,
                validation_scope="whole_document",
                rule_code=finding["rule_code"],
                status=finding["status"],
                details={
                    **finding["details"],
                    "extraction_run_id": run.id,
                    "job_id": job.id,
                },
            ))

    if structured_parse is not None and any(f.field_status != "missing" for f in structured_parse.fields):
        for field in structured_parse.fields:
            db.add(ExtractedField(
                extraction_run_id=run.id,
                field_name=field.field_name,
                raw_value=field.raw_value,
                normalized_value=field.normalized_value,
                field_status=field.field_status,
                extraction_method=field.extraction_method,
                confidence=field.confidence,
                source_anchor=field.source_anchor,
            ))
        is_ocr_parse = structured_parse.fields[0].extraction_method == "ocr"
        failed_rules = [
            f["rule_code"]
            for f in structured_parse.findings
            if f["status"] == "failed" and (is_ocr_parse or f["rule_code"] != "required_fields_present")
        ]
        if structured_parse.has_fields_needing_review and run.status == "succeeded":
            # Conflicts from either PDF text-layer or OCR are reviewable evidence,
            # never a reason to hide/reject the document or permit automatic export.
            run.status = "needs_review"
        if failed_rules or structured_parse.has_fields_needing_review:
            run.metadata_json = {
                **(run.metadata_json or {}),
                "fields_needing_review": structured_parse.has_fields_needing_review,
                "validation_failed_rules": failed_rules,
            }
        # G4T-29 must validate structured PDF text/OCR fields too, not XML only.
        db.flush()
        save_field_validations(db, run)

    db.flush()

    if ocr_results and len(unreadable_pages) == result.page_count:
        raise JobError("parser_error")
    return run


def _resolve_ocr_backend(ocr_backend: OcrBackendFn | None) -> OcrBackendFn | None:
    if ocr_backend is not None:
        return ocr_backend
    if is_ocr_enabled():
        return default_ocr_backend
    return None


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

    active_backend = _resolve_ocr_backend(ocr_backend)
    ocr_results: dict[int, OcrPageResult] = {}
    if result.ocr_pages and active_backend is not None:
        try:
            ocr_results = ocr_pdf_pages(data, result.ocr_pages, backend=active_backend)
        except OcrError as err:
            db.add(ExtractionRun(client_id=document.client_id, document_id=document.id, job_id=job.id,
                                 extractor_name=f"{PDF_EXTRACTOR}+{OCR_ENGINE_NAME}", extractor_version=PDF_VERSION,
                                 status="failed", finished_at=_now(), error_code=err.code))
            db.flush()
            raise JobError(err.code) from err

    # Classify first: receipts/notices are not invoices and must not be rejected by
    # invoice-party ownership rules. Unknown/MIXED documents remain reviewable.
    ownership_parse = None
    if ocr_results and any(page.has_text for page in ocr_results.values()):
        ownership_parse = parse_invoice_ocr_results(
            _combined_pdf_ocr_pages(result, ocr_results)
        )
    elif any(page.has_text_layer for page in result.pages):
        ownership_parse = parse_invoice_pdf_text_results(result.pages)

    save_pdf_text_result(db, job, document, result, ocr_results=ocr_results)
    if ownership_parse is not None and ownership_parse.document_type not in {"unknown", "MIXED"}:
        try:
            assert_document_ownership(
                db,
                document,
                ownership_parse.document_type,
                ownership_parse.field("seller_tax_id"),
                ownership_parse.field("buyer_tax_id"),
            )
        except JobError as exc:
            if exc.code != "ownership_mismatch":
                raise
            _mark_requester_rejection(db, document, "ownership_mismatch")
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
    active_backend = _resolve_ocr_backend(ocr_backend)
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

    prep_meta = ocr_page.preprocess_metadata or {}
    is_blurry = bool(prep_meta.get("is_blurry"))
    threshold = low_confidence_threshold()
    ocr_parse = parse_invoice_ocr_results([ocr_page])
    classification = _classification_metadata(classify_text(ocr_page.text).to_dict(), ocr_parse.document_type)
    needs_review = (
        (ocr_page.confidence is not None and ocr_page.confidence < threshold)
        or is_blurry
        or ocr_parse.has_fields_needing_review
        or ocr_parse.document_type in {"unknown", "MIXED"}
        or classification.get("classification_status") == "needs_review"
    )

    run = ExtractionRun(
        client_id=document.client_id,
        document_id=document.id,
        job_id=job.id,
        extractor_name=OCR_ENGINE_NAME,
        extractor_version=OCR_ENGINE_VERSION,
        status="needs_review" if needs_review else "succeeded",
        finished_at=_now(),
        metadata_json={
            "page_count": 1,
            "ocr_pages": [1],
            "needs_review": needs_review,
            "fields_needing_review": ocr_parse.has_fields_needing_review,
            "document_type": (
                "MIXED"
                if (ocr_parse.document_type or "").lower() == "mixed"
                else ocr_parse.document_type
            ),
            "classification": {
                **classification,
                "document_type": (
                    "MIXED"
                    if (ocr_parse.document_type or "").lower() == "mixed"
                    else ocr_parse.document_type
                ),
            },
            "validation_failed_rules": [f["rule_code"] for f in ocr_parse.findings if f["status"] == "failed"],
            "preprocessing": prep_meta,
        },
    )
    db.add(run)
    db.flush()
    db.add(
        ExtractedField(
            extraction_run_id=run.id,
            field_name="page_text",
            raw_value=ocr_page.raw_text,
            normalized_value=ocr_page.text,
            field_status="present",
            extraction_method="ocr",
            confidence=ocr_page.confidence,
            source_anchor={"page_number": 1, "char_count": ocr_page.char_count, "reason": ocr_page.reason},
        )
    )
    for field in ocr_parse.fields:
        db.add(
            ExtractedField(
                extraction_run_id=run.id,
                field_name=field.field_name,
                raw_value=field.raw_value,
                normalized_value=field.normalized_value,
                field_status=field.field_status,
                extraction_method=field.extraction_method,
                confidence=field.confidence,
                source_anchor=field.source_anchor,
            )
        )
    db.add(
        DocumentValidation(
            document_id=document.id,
            validation_scope="whole_document",
            rule_code="ocr_text_extracted",
            status="passed",
            details={
                "page_count": 1,
                "confidence": ocr_page.confidence,
                "is_blurry": is_blurry,
                "extraction_run_id": run.id,
                "job_id": job.id,
            },
        )
    )
    if is_blurry or (ocr_page.confidence is not None and ocr_page.confidence < threshold):
        db.add(DocumentValidation(document_id=document.id, validation_scope="whole_document",
            rule_code="ocr_image_quality", status="failed",
            details={"blocking": True, "is_blurry": is_blurry, "confidence": ocr_page.confidence,
                     "reason": "Image quality or OCR page confidence requires review",
                     "extraction_run_id": run.id, "job_id": job.id}))
    for finding in ocr_parse.findings:
        db.add(
            DocumentValidation(
                document_id=document.id,
                validation_scope="whole_document",
                rule_code=finding["rule_code"],
                status=finding["status"],
                details={**finding["details"], "extraction_run_id": run.id, "job_id": job.id},
            )
        )
    db.flush()
    save_field_validations(db, run)
    db.flush()

    if ocr_parse.document_type not in {"unknown", "MIXED"}:
        try:
            assert_document_ownership(
                db, document, ocr_parse.document_type,
                ocr_parse.field("seller_tax_id"), ocr_parse.field("buyer_tax_id"),
            )
        except JobError as exc:
            if exc.code != "ownership_mismatch":
                raise
            _mark_requester_rejection(db, document, "ownership_mismatch")
    return f"{OCR_ENGINE_NAME} {OCR_ENGINE_VERSION}"


def record_not_checked(
    db: Session,
    job: ProcessingJob,
    document: Document,
) -> DocumentValidation | None:
    """Only record not_checked when structured validation is unavailable."""
    run = db.scalar(
        select(ExtractionRun)
        .where(ExtractionRun.job_id == job.id)
        .order_by(ExtractionRun.started_at.desc(), ExtractionRun.id.desc())
        .limit(1)
    )

    if run is not None:
        existing = db.scalars(
            select(DocumentValidation).where(
                DocumentValidation.document_id == document.id,
                DocumentValidation.rule_code == "document_type_identified",
            )
        ).all()

        if any(
            (row.details or {}).get("extraction_run_id") == run.id
            for row in existing
        ):
            return None

    finding = not_checked_finding(document.mime_type)

    row = DocumentValidation(
        document_id=document.id,
        validation_scope="whole_document",
        rule_code=finding["rule_code"],
        status=finding["status"],
        details={
            **finding["details"],
            "extraction_run_id": run.id if run else None,
            "job_id": job.id,
        },
    )

    db.add(row)
    db.flush()
    return row

def extract_processor(
    job: ProcessingJob,
    data: bytes,
    ocr_backend: OcrBackendFn | None = None,
) -> str:
    """Bộ xử lý mặc định của worker. Trả phiên bản bộ xử lý; lỗi thì ném JobError với mã an toàn."""
    db = object_session(job)
    document = db.get(Document, job.document_id)
    if document.mime_type == PDF_MIME:
        version = _process_pdf(db, job, document, data, ocr_backend=ocr_backend)
        record_not_checked(db, job, document)
        return version
    if document.mime_type in IMAGE_MIMES:
        version = _process_image(db, job, document, data, ocr_backend=ocr_backend)
        record_not_checked(db, job, document)
        return version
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
    run = save_xml_result(db, job, document, result)
    save_field_validations(db, run)
    try:
        assert_document_ownership(
            db, document, "tax_invoice",
            result.field("seller_tax_id"), result.field("buyer_tax_id"),
        )
    except JobError as exc:
        if exc.code != "ownership_mismatch":
            raise
        _mark_requester_rejection(db, document, "ownership_mismatch")
    return f"{PARSER_NAME} {PARSER_VERSION}"
    