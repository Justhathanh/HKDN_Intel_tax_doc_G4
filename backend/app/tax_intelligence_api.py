import csv
import hashlib
import io
import unicodedata
from calendar import monthrange
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, Field, HttpUrl, field_validator
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, review
from .audit import add_audit, log_audit
from .auth import User, current_user
from .authz import (
    DOCUMENT_READ,
    DOCUMENT_READ_OWN,
    EXPORT_CREATE,
    batch_for,
    engagement_permissions,
    require_system,
)
from .db import get_db
from .domain_models import (
    ApprovalRecord,
    AuditLog,
    DocumentValidation,
    ExtractedField,
    FieldValidation,
    TaxReconciliation,
    TaxRuleVersion,
)
from .errors import ApiError
from .models import Batch, Document, StateEvent, Submission
from .system_audit import commit_system_audit
from .storage import StorageIntegrityError

router = APIRouter(prefix="/tax-intelligence", tags=["Tax intelligence"])
MAX_LEDGER_SIZE = 5 * 1024 * 1024
MAX_LEDGER_ROWS = 5000
DEFAULT_RULE_SETTINGS = {
    "low_confidence_threshold": 0.75,
    "check_duplicates": True,
    "check_validation": True,
    "check_invoice_chain": True,
}
LEDGER_HEADERS = {
    "tax_id": ("tax_id", "seller_tax_id", "mst", "ma_so_thue", "ma_so_thue_nguoi_ban"),
    "invoice_number": ("invoice_number", "invoice_no", "so_hoa_don", "shdon"),
    "invoice_series": ("invoice_series", "series", "ky_hieu", "ky_hieu_hoa_don"),
    "issue_date": ("issue_date", "invoice_date", "ngay_hoa_don", "ngay_lap"),
    "net_amount": ("net_amount", "subtotal", "tien_truoc_thue", "tien_hang"),
    "vat_amount": ("vat_amount", "tax_amount", "tien_thue", "tien_thue_gtgt"),
    "gross_amount": ("gross_amount", "total_amount", "tong_tien", "tong_thanh_toan"),
}
FIELD_LABELS = {
    "seller_tax_id": "Mã số thuế người bán",
    "invoice_number": "Số hóa đơn",
    "invoice_series": "Ký hiệu hóa đơn",
    "issue_date": "Ngày hóa đơn",
    "net_total": "Tiền trước thuế",
    "tax_total": "Tiền thuế",
    "gross_total": "Tổng thanh toán",
}


class RuleSettings(BaseModel):
    low_confidence_threshold: float = Field(ge=0, le=1)
    check_duplicates: bool = True
    check_validation: bool = True
    check_invoice_chain: bool = True


class RuleVersionIn(BaseModel):
    version: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    effective_from: date
    source_url: HttpUrl
    note: str = Field(min_length=1, max_length=2000)
    settings: RuleSettings

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str) -> str:
        return value.strip()


def _clean_header(value: str | None) -> str:
    basic = unicodedata.normalize("NFKD", (value or "").strip().casefold())
    return "".join(char for char in basic if not unicodedata.combining(char)).replace(" ", "_")


def _money(value: str | None) -> Decimal | None:
    raw = (value or "").strip().replace("\u00a0", "").replace(" ", "")
    if not raw:
        return None
    if raw.startswith("(") and raw.endswith(")"):
        raw = "-" + raw[1:-1]
    if raw.count(",") and raw.count("."):
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        last = raw.rsplit(",", 1)[-1]
        raw = raw.replace(",", ".") if len(last) in (1, 2) else raw.replace(",", "")
    elif raw.count(".") > 1:
        groups = raw.split(".")
        raw = "".join(groups[:-1]) + "." + groups[-1] if len(groups[-1]) in (1, 2) else "".join(groups)
    try:
        result = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("Số tiền không hợp lệ.") from exc
    if not result.is_finite() or abs(result) > Decimal("999999999999999999"):
        raise ValueError("Số tiền vượt giới hạn.")
    return result


def _invoice_date(value: str | None) -> date:
    raw = (value or "").strip()
    for form in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, form).date()
        except ValueError:
            pass
    raise ValueError("Ngày phải theo dạng YYYY-MM-DD hoặc DD/MM/YYYY.")


def _invoice_key(tax_id, series, number, issue_date):
    if not tax_id or not series or not number or issue_date is None:
        return None
    return (str(tax_id).strip(), str(series).strip().upper(), str(number).strip().lstrip("0") or "0", issue_date)


def parse_ledger_csv(data: bytes) -> list[dict]:
    if not data or len(data) > MAX_LEDGER_SIZE:
        raise ApiError("invalid_ledger")
    try:
        text = data.decode("utf-8-sig")
        sample = text[:8192]
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        header_map = {}
        for column in reader.fieldnames or []:
            cleaned = _clean_header(column)
            for name, aliases in LEDGER_HEADERS.items():
                if cleaned in aliases:
                    header_map[name] = column
        if any(name not in header_map for name in LEDGER_HEADERS):
            raise ValueError("Thiếu cột bắt buộc.")
        rows = []
        for row_no, raw in enumerate(reader, start=2):
            if row_no > MAX_LEDGER_ROWS + 1:
                raise ValueError("Bảng kê có quá nhiều dòng.")
            if not any((value or "").strip() for value in raw.values()):
                continue
            date_value = _invoice_date(raw.get(header_map["issue_date"]))
            tax_id = (raw.get(header_map["tax_id"]) or "").strip()
            number = (raw.get(header_map["invoice_number"]) or "").strip()
            series = (raw.get(header_map["invoice_series"]) or "").strip()
            if not tax_id or not number or not series:
                raise ValueError(f"Dòng {row_no} thiếu mã số thuế hoặc thông tin hóa đơn.")
            rows.append({
                "row_no": row_no,
                "tax_id": tax_id,
                "invoice_number": number,
                "invoice_series": series,
                "issue_date": date_value,
                "net_amount": _money(raw.get(header_map["net_amount"])),
                "vat_amount": _money(raw.get(header_map["vat_amount"])),
                "gross_amount": _money(raw.get(header_map["gross_amount"])),
            })
        if not rows:
            raise ValueError("Bảng kê không có dữ liệu.")
        return rows
    except (UnicodeDecodeError, csv.Error, ValueError, TypeError) as exc:
        raise ApiError("invalid_ledger") from exc


def _rule_settings(db: Session, as_of: date):
    rule = db.scalar(
        select(TaxRuleVersion)
        .where(TaxRuleVersion.effective_from <= as_of)
        .order_by(TaxRuleVersion.effective_from.desc(), TaxRuleVersion.created_at.desc())
        .limit(1)
    )
    if rule is None:
        return {
            "version": "baseline-1",
            "effective_from": None,
            "source_url": None,
            "note": "Bộ quy tắc kiểm tra dữ liệu nội bộ; không thay thế kết luận của cơ quan thuế.",
            "settings": dict(DEFAULT_RULE_SETTINGS),
        }
    return {
        "version": rule.version,
        "effective_from": rule.effective_from.isoformat(),
        "source_url": rule.source_url,
        "note": rule.note,
        "settings": dict(rule.settings),
    }


def _visible_batch_documents(db: Session, user: User, batch: Batch):
    permissions = engagement_permissions(user, batch.client_id, batch.engagement_id)
    if not permissions:
        raise ApiError("not_found")
    if not (permissions & {DOCUMENT_READ, DOCUMENT_READ_OWN, EXPORT_CREATE}):
        raise ApiError("forbidden")
    stmt = (
        select(Document)
        .join(Submission, Submission.document_id == Document.id)
        .where(Submission.batch_id == batch.id, Submission.document_id.is_not(None))
    )
    if DOCUMENT_READ not in permissions:
        stmt = stmt.where(Submission.actor == user.name)
    return list(db.scalars(stmt.order_by(Document.received_at, Document.id)).unique())


def _field_values(db: Session, document: Document):
    run = review.latest_run(db, document.id)
    if run is None:
        return None, {}
    values = {}
    fields = review.run_fields(db, run)
    for field in fields:
        values[field.field_name] = {
            "value": review.effective_value(field),
            "confidence": float(field.confidence) if field.confidence is not None else None,
            "method": "manual" if field.corrected_value is not None else field.extraction_method,
            "anchor": field.source_anchor,
            "field_id": field.id,
        }
    return run, values


def _as_decimal(value):
    if value is None:
        return None
    try:
        return Decimal(str(value).replace(",", "."))
    except InvalidOperation:
        return None


def _add_finding(findings, *, code, label, explanation, score, document_id=None,
                 ledger_row=None, field_name=None, expected=None, actual=None):
    findings.append({
        "code": code,
        "label": label,
        "explanation": explanation,
        "risk_points": score,
        "document_id": document_id,
        "ledger_row": ledger_row,
        "field_name": field_name,
        "expected": None if expected is None else str(expected),
        "actual": None if actual is None else str(actual),
    })


def _invoice_record(document, fields, run):
    def value(name):
        item = fields.get(name)
        return item.get("value") if item else None

    issue_date = None
    raw_date = value("issue_date")
    if raw_date:
        try:
            issue_date = date.fromisoformat(str(raw_date)[:10])
        except ValueError:
            try:
                issue_date = _invoice_date(str(raw_date))
            except ValueError:
                issue_date = None
    key = _invoice_key(value("seller_tax_id"), value("invoice_series"), value("invoice_number"), issue_date)
    return {
        "document_id": document.id,
        "file_name": document.original_name,
        "sha256": document.sha256,
        "status": document.status,
        "review_status": document.review_status,
        "run_id": run.id if run else None,
        "key": key,
        "fields": fields,
    }


def _make_result(db: Session, *, batch: Batch, user: User, period: str,
                 ledger_rows: list[dict], documents: list[Document]):
    year, month = (int(part) for part in period.split("-"))
    start = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])
    rules = _rule_settings(db, end)
    settings = rules["settings"]
    ledger = [row for row in ledger_rows if start <= row["issue_date"] <= end]
    outside_rows = len(ledger_rows) - len(ledger)
    system_records, all_records = [], []
    document_by_id = {document.id: document for document in documents}
    for document in documents:
        run, fields = _field_values(db, document)
        record = _invoice_record(document, fields, run)
        all_records.append(record)
        issue_date = record["key"][3] if record["key"] else None
        if issue_date and start <= issue_date <= end:
            system_records.append(record)

    findings = []
    ledger_by_key, system_by_key = {}, {}
    for row in ledger:
        key = _invoice_key(row["tax_id"], row["invoice_series"], row["invoice_number"], row["issue_date"])
        row["key"] = key
        ledger_by_key.setdefault(key, []).append(row)
    for record in system_records:
        if record["key"]:
            system_by_key.setdefault(record["key"], []).append(record)
        elif record["fields"]:
            _add_finding(
                findings, code="invoice_identity_missing", label="Thiếu thông tin định danh",
                explanation="Không đủ MST, ký hiệu, số hóa đơn hoặc ngày để đối soát tự động.",
                score=30, document_id=record["document_id"],
            )
    if settings.get("check_duplicates", True):
        for rows in ledger_by_key.values():
            if len(rows) > 1:
                for row in rows:
                    _add_finding(findings, code="ledger_duplicate", label="Dòng bị trùng trong bảng kê",
                                 explanation="Cùng mã số thuế, ký hiệu, số hóa đơn và ngày xuất hiện nhiều lần.",
                                 score=35, ledger_row=row["row_no"])
        for records in system_by_key.values():
            if len(records) > 1:
                for record in records:
                    _add_finding(findings, code="system_duplicate", label="Hồ sơ trùng trong hệ thống",
                                 explanation="Nhiều tài liệu có cùng khóa hóa đơn trong lô đang đối soát.",
                                 score=45, document_id=record["document_id"])

    for key, rows in ledger_by_key.items():
        if key not in system_by_key:
            for row in rows:
                _add_finding(findings, code="missing_in_system", label="Có trong bảng kê, chưa thấy hồ sơ",
                             explanation="Không tìm thấy hóa đơn khớp trong các chứng từ được phép xem thuộc lô.",
                             score=40, ledger_row=row["row_no"])
    for key, records in system_by_key.items():
        if key not in ledger_by_key:
            for record in records:
                _add_finding(findings, code="missing_in_ledger", label="Có hồ sơ, thiếu trong bảng kê",
                             explanation="Hóa đơn thuộc kỳ đối soát nhưng không có dòng khớp trong bảng kê nhập.",
                             score=40, document_id=record["document_id"])

    for key in set(ledger_by_key) & set(system_by_key):
        row = ledger_by_key[key][0]
        record = system_by_key[key][0]
        for source_name, field_name in (
            ("net_amount", "net_total"),
            ("vat_amount", "tax_total"),
            ("gross_amount", "gross_total"),
        ):
            expected = row[source_name]
            actual = _as_decimal((record["fields"].get(field_name) or {}).get("value"))
            if expected is not None and actual is not None and abs(expected - actual) > Decimal("1"):
                _add_finding(
                    findings, code="amount_mismatch", label=f"Lệch {FIELD_LABELS[field_name].lower()}",
                    explanation="Giá trị bảng kê và giá trị trích xuất chênh quá 1 VND; hãy kiểm tra chứng từ gốc.",
                    score=35, document_id=record["document_id"], ledger_row=row["row_no"],
                    field_name=field_name, expected=expected, actual=actual,
                )
            elif expected is not None and actual is None:
                _add_finding(
                    findings, code="amount_not_extracted", label=f"Chưa trích xuất {FIELD_LABELS[field_name].lower()}",
                    explanation="Bảng kê có số tiền nhưng hồ sơ chưa có giá trị tương ứng để so sánh.",
                    score=25, document_id=record["document_id"], ledger_row=row["row_no"],
                    field_name=field_name, expected=expected,
                )

    for record in system_records:
        if settings.get("check_validation", True):
            run = review.latest_run(db, record["document_id"])
            if run:
                fields = review.run_fields(db, run)
                field_ids = [field.id for field in fields]
                if field_ids:
                    checks = [
                        check for check in review.current_field_validations(db, run)
                        if check.status in ("failed", "warning")
                    ]
                    for check in checks:
                        _add_finding(
                            findings, code=f"validation_{check.status}", label="Có kết quả kiểm tra cần xem",
                            explanation=check.message or f"Mã quy tắc {check.rule_code} cần được người dùng xem lại.",
                            score=45 if check.status == "failed" else 20,
                            document_id=record["document_id"], field_name=check.rule_code,
                        )
                doc_checks = [
                    check for check in review.current_document_validations(db, record["document_id"], run)
                    if check.status in ("failed", "warning")
                ]
                for check in doc_checks:
                    _add_finding(
                        findings, code=f"document_validation_{check.status}",
                        label="Kiểm tra tổng thể có ngoại lệ",
                        explanation=check.message or f"Mã quy tắc {check.rule_code} cần được người dùng xem lại.",
                        score=45 if check.status == "failed" else 20,
                        document_id=record["document_id"], field_name=check.rule_code,
                    )

        low_values = [
            item for item in record["fields"].values()
            if item.get("confidence") is not None
            and item["confidence"] < settings.get("low_confidence_threshold", 0.75)
        ]
        if low_values:
            _add_finding(
                findings, code="low_confidence", label="Độ tin cậy trích xuất thấp",
                explanation=f"Có {len(low_values)} trường dưới ngưỡng {settings.get('low_confidence_threshold', 0.75):.0%}; cần đối chiếu bản gốc.",
                score=25, document_id=record["document_id"],
            )

    chains = []
    if settings.get("check_invoice_chain", True):
        by_seller_number = {}
        for record in all_records:
            fields = record["fields"]
            seller = (fields.get("seller_tax_id") or {}).get("value")
            series = (fields.get("invoice_series") or {}).get("value")
            number = (fields.get("invoice_number") or {}).get("value")
            if seller and number:
                by_seller_number.setdefault((str(seller).strip(), str(series or "").strip().upper(),
                                             str(number).strip().lstrip("0") or "0"), []).append(record)
        for record in all_records:
            fields = record["fields"]
            related_no = (fields.get("related_invoice_number") or {}).get("value")
            related_nature = (fields.get("related_invoice_nature") or {}).get("value")
            if not related_no:
                continue
            seller = (fields.get("seller_tax_id") or {}).get("value")
            related_series = (fields.get("related_invoice_series") or {}).get("value")
            series = related_series or (fields.get("invoice_series") or {}).get("value") or ""
            candidates = by_seller_number.get(
                (str(seller or "").strip(), str(series).strip().upper(),
                 str(related_no).strip().lstrip("0") or "0"), []
            )
            relation_name = "điều chỉnh/thay thế/tham chiếu" + (
                f" ({related_nature})" if related_nature else ""
            )
            if candidates:
                for candidate in candidates:
                    chains.append({
                        "from_document_id": record["document_id"],
                        "from_invoice_number": (fields.get("invoice_number") or {}).get("value"),
                        "to_document_id": candidate["document_id"],
                        "to_invoice_number": related_no,
                        "relation": relation_name,
                    })
            else:
                _add_finding(
                    findings, code="invoice_chain_target_missing", label="Chưa nối được hóa đơn liên quan",
                    explanation=f"Tài liệu tham chiếu số {related_no} nhưng không tìm thấy hồ sơ tương ứng trong phạm vi lô hiện tại.",
                    score=30, document_id=record["document_id"], field_name="related_invoice_number",
                    expected=related_no,
                )

    grouped = {}
    for finding in findings:
        if finding.get("document_id"):
            grouped.setdefault(finding["document_id"], []).append(finding)
    queue = []
    for document_id, record_findings in grouped.items():
        score = min(100, sum(item["risk_points"] for item in record_findings))
        priority = "Ưu tiên cao" if score >= 60 else "Cần xem" if score >= 30 else "Theo dõi"
        document = document_by_id[document_id]
        queue.append({
            "document_id": document_id,
            "file_name": document.original_name,
            "invoice_number": (
                (next((r for r in system_records if r["document_id"] == document_id), {})
                 .get("fields", {}).get("invoice_number") or {}).get("value")
            ),
            "score": score,
            "priority": priority,
            "reasons": list(dict.fromkeys(item["label"] for item in record_findings)),
            "finding_codes": list(dict.fromkeys(item["code"] for item in record_findings)),
        })
    queue.sort(key=lambda item: (-item["score"], item["file_name"].casefold()))
    findings.sort(key=lambda item: (-item["risk_points"], item.get("document_id") or "", item.get("ledger_row") or 0))
    return {
        "period": period,
        "batch_id": batch.id,
        "rule": rules,
        "summary": {
            "ledger_rows": len(ledger),
            "ledger_rows_outside_period": outside_rows,
            "system_invoices": len(system_records),
            "matched_invoices": len(set(ledger_by_key) & set(system_by_key)),
            "findings": len(findings),
            "priority_documents": len(queue),
            "high_priority_documents": sum(item["score"] >= 60 for item in queue),
        },
        "findings": findings,
        "priority_queue": queue,
        "invoice_chains": chains,
        "documents": [
            {
                "document_id": record["document_id"],
                "file_name": record["file_name"],
                "sha256": record["sha256"],
                "run_id": record["run_id"],
                "invoice_number": (record["fields"].get("invoice_number") or {}).get("value"),
                "issue_date": record["key"][3].isoformat() if record["key"] else None,
                "finding_codes": [
                    item["code"] for item in findings if item.get("document_id") == record["document_id"]
                ],
            }
            for record in system_records
        ],
        "notice": "Các kết quả chỉ là tín hiệu hỗ trợ đối soát; không xác nhận tính hợp pháp của hóa đơn.",
    }


def _report_out(report: TaxReconciliation):
    return {
        "id": report.id,
        "client_id": report.client_id,
        "batch_id": report.batch_id,
        "period": report.period,
        "rule_version": report.rule_version,
        "requested_by": report.requested_by,
        "status": report.status,
        "created_at": report.created_at.isoformat(),
        "summary": report.result.get("summary", {}),
    }


@router.get("/scopes")
def list_scopes(db: Session = Depends(get_db), user: User = Depends(current_user)):
    items = []
    for (client_id, engagement_id), _roles in user.engagement_roles.items():
        permissions = engagement_permissions(user, client_id, engagement_id)
        if not (permissions & {DOCUMENT_READ, DOCUMENT_READ_OWN, EXPORT_CREATE}):
            continue
        batches = db.scalars(
            select(Batch).where(Batch.client_id == client_id, Batch.engagement_id == engagement_id)
            .order_by(Batch.created_at.desc(), Batch.id)
        ).all()
        for batch in batches:
            items.append({
                "id": batch.id,
                "client_id": batch.client_id,
                "engagement_id": batch.engagement_id,
                "entity_id": batch.entity_id,
                "created_at": batch.created_at.isoformat() if batch.created_at else None,
            })
    return items


@router.get("/rule-versions")
def list_rule_versions(
    as_of: date = Query(default_factory=date.today),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    rows = db.scalars(
        select(TaxRuleVersion).where(TaxRuleVersion.effective_from <= as_of)
        .order_by(TaxRuleVersion.effective_from.desc(), TaxRuleVersion.created_at.desc())
    ).all()
    active = _rule_settings(db, as_of)
    return {
        "as_of": as_of.isoformat(),
        "active": active,
        "versions": [{
            "id": row.id,
            "version": row.version,
            "effective_from": row.effective_from.isoformat(),
            "source_url": row.source_url,
            "note": row.note,
            "settings": row.settings,
            "created_by": row.created_by,
            "created_at": row.created_at.isoformat(),
        } for row in rows],
    }


@router.post("/rule-versions", status_code=201)
def create_rule_version(
    body: RuleVersionIn,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    require_system(user, "client.list_all")
    parsed = urlparse(str(body.source_url))
    if parsed.scheme != "https" or not parsed.netloc:
        raise ApiError("invalid_tax_rule")
    row = TaxRuleVersion(
        version=body.version,
        effective_from=body.effective_from,
        source_url=str(body.source_url),
        note=body.note,
        settings=body.settings.model_dump(),
        created_by=user.name,
    )
    db.add(row)
    try:
        commit_system_audit(
            db,
            actor=user.name,
            target=body.version,
            action="tax_rule_version_created",
            effective_from=body.effective_from.isoformat(),
            source_host=parsed.netloc,
        )
    except IntegrityError:
        db.rollback()
        raise ApiError("invalid_tax_rule") from None
    return {
        "id": row.id,
        "version": row.version,
        "effective_from": row.effective_from.isoformat(),
        "source_url": row.source_url,
        "note": row.note,
        "settings": row.settings,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
    }


@router.post("/reconciliations", status_code=201)
async def create_reconciliation(
    batch_id: Annotated[str, Form(min_length=1, max_length=36)],
    period: Annotated[str, Form(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")],
    ledger_file: Annotated[UploadFile, File()],
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    batch, _ = batch_for(db, user, batch_id)
    content = await ledger_file.read(MAX_LEDGER_SIZE + 1)
    ledger_rows = parse_ledger_csv(content)
    documents = _visible_batch_documents(db, user, batch)
    result = _make_result(db, batch=batch, user=user, period=period,
                          ledger_rows=ledger_rows, documents=documents)
    report = TaxReconciliation(
        client_id=batch.client_id,
        batch_id=batch.id,
        period=period,
        rule_version=result["rule"]["version"],
        requested_by=user.name,
        status="completed",
        result=result,
    )
    db.add(report)
    db.flush()
    correlation_id = add_audit(
        db,
        client_id=batch.client_id,
        entity_type="tax_reconciliation",
        entity_id=report.id,
        action="tax_reconciliation_completed",
        actor=user.name,
        data={
            "batch_id": batch.id,
            "period": period,
            "rule_version": report.rule_version,
            "ledger_rows": result["summary"]["ledger_rows"],
            "findings": result["summary"]["findings"],
        },
    )
    db.commit()
    log_audit(action="tax_reconciliation_completed", outcome="success",
              entity_type="tax_reconciliation", entity_id=report.id,
              correlation_id=correlation_id)
    return {"id": report.id, **result, "created_at": report.created_at.isoformat()}


@router.get("/reconciliations")
def list_reconciliations(
    batch_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    visible_batch_ids = set()
    for (client_id, engagement_id), _roles in user.engagement_roles.items():
        permissions = engagement_permissions(user, client_id, engagement_id)
        if not (permissions & {DOCUMENT_READ, DOCUMENT_READ_OWN, EXPORT_CREATE}):
            continue
        visible_batch_ids.update(db.scalars(
            select(Batch.id).where(Batch.client_id == client_id, Batch.engagement_id == engagement_id)
        ))
    if not visible_batch_ids:
        return []
    all_report_batch_ids = set()
    own_report_batch_ids = set()
    for (client_id, engagement_id), _roles in user.engagement_roles.items():
        permissions = engagement_permissions(user, client_id, engagement_id)
        if not (permissions & {DOCUMENT_READ, DOCUMENT_READ_OWN, EXPORT_CREATE}):
            continue
        batch_ids = set(db.scalars(
            select(Batch.id).where(Batch.client_id == client_id, Batch.engagement_id == engagement_id)
        ))
        if DOCUMENT_READ in permissions:
            all_report_batch_ids.update(batch_ids)
        else:
            own_report_batch_ids.update(batch_ids)
    access_conditions = []
    if all_report_batch_ids:
        access_conditions.append(TaxReconciliation.batch_id.in_(all_report_batch_ids))
    if own_report_batch_ids:
        access_conditions.append(and_(
            TaxReconciliation.batch_id.in_(own_report_batch_ids),
            TaxReconciliation.requested_by == user.name,
        ))
    stmt = select(TaxReconciliation).where(or_(*access_conditions))
    if batch_id:
        if batch_id not in visible_batch_ids:
            raise ApiError("not_found")
        stmt = stmt.where(TaxReconciliation.batch_id == batch_id)
    rows = db.scalars(stmt.order_by(TaxReconciliation.created_at.desc(), TaxReconciliation.id)
                      .offset(offset).limit(limit)).all()
    return [_report_out(row) for row in rows]


def _report_for(db: Session, user: User, report_id: str):
    report = db.get(TaxReconciliation, report_id)
    if report is None:
        raise ApiError("not_found")
    batch, _ = batch_for(db, user, report.batch_id)
    permissions = engagement_permissions(user, batch.client_id, batch.engagement_id)
    if DOCUMENT_READ not in permissions and report.requested_by != user.name:
        raise ApiError("not_found")
    return report, batch


@router.get("/reconciliations/{report_id}")
def get_reconciliation(report_id: str, db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    report, _ = _report_for(db, user, report_id)
    return {**_report_out(report), **report.result}


@router.get("/reconciliations/{report_id}/evidence")
def get_evidence_pack(report_id: str, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    report, batch = _report_for(db, user, report_id)
    visible = {document.id: document for document in _visible_batch_documents(db, user, batch)}
    original_rows = []
    for item in report.result.get("documents", []):
        document = visible.get(item["document_id"])
        if document is None:
            continue
        run = review.latest_run(db, document.id)
        fields = review.run_fields(db, run) if run else []
        field_data = [{
            "field_name": field.field_name,
            "raw_value": field.raw_value,
            "normalized_value": review.effective_value(field),
            "extraction_method": "manual" if field.corrected_value is not None else field.extraction_method,
            "confidence": float(field.confidence) if field.confidence is not None else None,
            "source_anchor": field.source_anchor,
            "corrected_by": field.corrected_by,
            "corrected_at": field.corrected_at.isoformat() if field.corrected_at else None,
            "correction_reason": field.correction_reason,
        } for field in fields]
        state_rows = db.scalars(
            select(StateEvent).where(StateEvent.document_id == document.id)
            .order_by(StateEvent.at, StateEvent.id)
        ).all()
        approval_rows = db.scalars(
            select(ApprovalRecord).where(ApprovalRecord.document_id == document.id)
            .order_by(ApprovalRecord.decided_at, ApprovalRecord.id)
        ).all()
        audit_rows = db.scalars(
            select(AuditLog).where(
                AuditLog.client_id == document.client_id,
                AuditLog.entity_type == "document",
                AuditLog.entity_id == document.id,
            ).order_by(AuditLog.created_at, AuditLog.id)
        ).all()
        validation_rows = db.scalars(
            select(DocumentValidation).where(DocumentValidation.document_id == document.id)
            .order_by(DocumentValidation.created_at, DocumentValidation.id)
        ).all()
        try:
            from .main import store
            raw_bytes = store.get(document.storage_key)
            actual_hash = hashlib.sha256(raw_bytes).hexdigest()
            if actual_hash != document.sha256:
                raise ApiError("original_tampered")
            original_check = "verified"
        except FileNotFoundError:
            original_check = "missing"
        except StorageIntegrityError as exc:
            raise ApiError("original_tampered") from exc
        original_rows.append({
            **item,
            "original": {
                "file_name": document.original_name,
                "sha256_expected": document.sha256,
                "sha256_actual": actual_hash if original_check == "verified" else None,
                "integrity": original_check,
                "download_endpoint": f"/documents/{document.id}/original",
            },
            "extraction_run": {
                "id": run.id,
                "extractor": run.extractor_name,
                "version": run.extractor_version,
                "status": run.status,
                "started_at": run.started_at.isoformat(),
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            } if run else None,
            "fields": field_data,
            "validations": [{
                "rule_code": item.rule_code,
                "status": item.status,
                "message": item.message,
                "details": item.details,
                "created_at": item.created_at.isoformat(),
            } for item in validation_rows],
            "workflow": [{
                "from_state": item.from_state,
                "to_state": item.to_state,
                "actor": item.actor,
                "reason": item.reason,
                "at": item.at.isoformat(),
            } for item in state_rows],
            "approvals": [{
                "decision": item.decision,
                "actor": item.actor,
                "reason": item.reason,
                "decided_at": item.decided_at.isoformat(),
            } for item in approval_rows],
            "audit": [{
                "action": item.action,
                "actor": item.actor,
                "outcome": (item.after_data or {}).get("outcome"),
                "correlation_id": item.correlation_id,
                "created_at": item.created_at.isoformat(),
            } for item in audit_rows],
        })
    cid = audit.correlation()
    add_audit(db, client_id=batch.client_id, entity_type="tax_reconciliation",
              entity_id=report.id, action="tax_evidence_downloaded", actor=user.name,
              correlation_id=cid, data={"documents": len(original_rows)})
    db.commit()
    log_audit(action="tax_evidence_downloaded", outcome="success",
              entity_type="tax_reconciliation", entity_id=report.id, correlation_id=cid)
    return {
        "pack_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "report": _report_out(report),
        "reconciliation": report.result,
        "documents": original_rows,
        "notice": "Gói bằng chứng hỗ trợ rà soát nội bộ; không phải kết luận pháp lý hay xác nhận từ cơ quan thuế.",
    }
