"""Benchmark chất lượng bóc tách OCR theo từng trường qua Worker thực tế (G4T-96)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import db as app_db  # noqa: E402
from app import worker as app_worker  # noqa: E402
from app.db import Base  # noqa: E402
from app.domain_models import ExtractedField, ExtractionRun, TaxEntity  # noqa: E402
from app.extraction import extract_processor  # noqa: E402
from app.models import Batch, Client, Document, Engagement, ProcessingJob  # noqa: E402
from app.ocr_handler import OcrPageResult, is_ocr_available  # noqa: E402
from app.ocr_invoice_parser import (  # noqa: E402
    ALL_OCR_FIELDS,
    CRITICAL_INVOICE_FIELDS,
    _clean_text_value,
    _normalize_currency,
    _normalize_tax_id,
    _normalize_vat_rate,
    _normalize_vn_decimal,
    critical_field_threshold,
    other_field_threshold,
)

DEFAULT_GT = BACKEND_DIR / "tests" / "fixtures" / "ground_truth.json"
DEFAULT_OUT = BACKEND_DIR / "benchmark_ocr_fields_report.json"
AMOUNT_FIELDS = {"net_total", "tax_total", "gross_total"}

FIELD_GROUPS: dict[str, tuple[str, ...]] = {
    "seller_buyer_name": ("seller_name", "buyer_name"),
    "tax_code": ("seller_tax_id", "buyer_tax_id"),
    "address": ("seller_address", "buyer_address"),
    "invoice_number": ("invoice_form", "invoice_series", "invoice_number"),
    "date": ("issue_date",),
    "amounts": ("net_total", "tax_total", "gross_total", "vat_rate"),
}

FIELD_LABELS_VN: dict[str, str] = {
    "invoice_form": "Mẫu số",
    "invoice_series": "Ký hiệu",
    "invoice_number": "Số",
    "issue_date": "Ngày lập",
    "currency": "Đơn vị tiền tệ",
    "seller_name": "Đơn vị bán hàng",
    "seller_tax_id": "Mã số thuế",
    "seller_address": "Địa chỉ",
    "buyer_name": "Tên đơn vị mua",
    "buyer_tax_id": "Mã số thuế",
    "buyer_address": "Địa chỉ",
    "vat_rate": "Thuế suất GTGT",
    "net_total": "Cộng tiền hàng",
    "tax_total": "Tiền thuế GTGT",
    "gross_total": "Tổng cộng tiền thanh toán",
    "tax_authority_code": "Mã của cơ quan thuế",
}


def _normalize_expected(field_name: str, expected: str) -> str:
    exp = expected.strip()
    if field_name in AMOUNT_FIELDS:
        norm, _ = _normalize_vn_decimal(exp)
        return norm or exp
    if field_name in {"seller_tax_id", "buyer_tax_id"}:
        norm, _ = _normalize_tax_id(exp)
        return norm or exp
    if field_name == "currency":
        norm, _ = _normalize_currency(exp)
        return norm or exp
    if field_name == "vat_rate":
        norm, _ = _normalize_vat_rate(exp)
        return norm or exp
    if field_name in {"invoice_form", "invoice_series", "tax_authority_code"}:
        return exp.upper()
    return _clean_text_value(exp)


def _exact_match(predicted_raw: str | None, expected: str) -> bool:
    if predicted_raw is None:
        return False
    return unicodedata.normalize("NFC", predicted_raw.strip()) == unicodedata.normalize("NFC", expected.strip())


def _normalized_match(field_name: str, predicted_norm: str | None, expected: str) -> bool:
    if predicted_norm is None:
        return False
    exp_norm = _normalize_expected(field_name, expected)
    if predicted_norm.strip() == exp_norm:
        return True
    if field_name in AMOUNT_FIELDS:
        try:
            return Decimal(predicted_norm.strip()) == Decimal(exp_norm)
        except InvalidOperation:
            return False
    return False


def _classify_error(
    field_name: str,
    pred_row: ExtractedField | None,
    run_meta: dict,
    expected: str,
    all_doc_fields: dict[str, ExtractedField],
) -> str:
    if run_meta.get("unreadable_pages") or run_meta.get("low_confidence_pages") or run_meta.get("preprocessing_warnings"):
        if pred_row is None or pred_row.field_status == "missing":
            return "preprocessing"
    if pred_row is None or pred_row.field_status == "missing":
        return "detection"
    if pred_row.field_status == "conflict":
        return "mapping"
    exp_norm = _normalize_expected(field_name, expected)
    for other_name, other_row in all_doc_fields.items():
        if other_name != field_name and other_row.normalized_value == exp_norm:
            return "mapping"
    if pred_row.normalized_value is None and pred_row.raw_value is not None:
        return "mapping"
    return "recognition"


def _simulated_ocr_backend_factory(gt_by_doc_name: dict[str, dict]):
    def _pages_for_fields(gt_fields: dict[str, object]) -> list[OcrPageResult]:
        lines: list[tuple[str, float | None]] = []
        in_buyer = False
        for key in ALL_OCR_FIELDS:
            if key == "line_items":
                continue
            val = gt_fields.get(key)
            if val is None or str(val).strip() == "":
                continue
            if key.startswith("buyer_") and not in_buyer:
                lines.append(("Người mua hàng:", 0.99))
                in_buyer = True
            label = FIELD_LABELS_VN[key]
            conf = 0.985 if key in CRITICAL_INVOICE_FIELDS else 0.96
            lines.append((f"{label}: {val}", conf))
        text = "\n".join(x[0] for x in lines)
        return [
            OcrPageResult(
                page_number=1,
                raw_text=text,
                text=text,
                char_count=len([c for c in text if not c.isspace()]),
                confidence=round(sum(x[1] for x in lines if x[1]) / max(len(lines), 1), 4),
                has_text=bool(lines),
                lines=lines,
            )
        ]

    class _FixtureOcrBackend:
        def __init__(self):
            self._items = list(gt_by_doc_name.values())
            self._current = self._items[0] if self._items else {"fields": {}}

        def set_current(self, meta: dict) -> None:
            self._current = meta

        def __call__(self, _image) -> tuple[str, float | None, list[tuple[str, float | None]]]:
            p = _pages_for_fields(self._current.get("fields", {}))[0]
            return (p.text, p.confidence, p.lines)

    return _FixtureOcrBackend()


def run_worker_benchmark(gt_path: Path, mode: str = "auto") -> dict:
    payload = json.loads(gt_path.read_text(encoding="utf-8"))
    files_map: dict[str, dict] = payload.get("files", payload)
    base_dir = gt_path.parent

    has_tesseract = is_ocr_available()
    if mode == "tesseract" and not has_tesseract:
        raise RuntimeError(
            "Tesseract OCR chưa có trên PATH của máy hiện tại. "
            "Hãy chạy trong container Docker hoặc dùng --mode auto / --mode worker-fixture."
        )
    use_fixture_backend = (mode == "worker-fixture") or (mode == "auto" and not has_tesseract)

    candidate_docs: dict[str, dict] = {}
    skipped_files: list[str] = []
    for name, meta in files_map.items():
        gt_fields = meta.get("fields", {})
        if not gt_fields or meta.get("expected_document_type", "INVOICE") != "INVOICE":
            # G4T-96 measures invoice-field OCR. Non-invoice tax notices/receipts
            # belong to a different parser and must not be benchmarked as invoices.
            skipped_files.append(name)
            continue
        rel = meta.get("relative_path", name)
        file_path = base_dir / rel
        suffix = file_path.suffix.lower()
        if suffix not in {".pdf", ".png", ".jpg", ".jpeg"} or not file_path.exists():
            skipped_files.append(name)
            continue
        if suffix == ".pdf":
            from app.pdf_text import extract_pdf_text
            if not extract_pdf_text(file_path.read_bytes()).ocr_pages:
                skipped_files.append(name)
                continue
        candidate_docs[name] = {**meta, "_resolved_path": str(file_path)}

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    stats: dict[str, dict] = {
        f: {
            "total_expected": 0,
            "exact_match": 0,
            "normalized_match": 0,
            "routed_needs_review": 0,
            "missing": 0,
            "confidences": [],
            "errors_by_category": {"preprocessing": 0, "detection": 0, "recognition": 0, "mapping": 0},
        }
        for f in ALL_OCR_FIELDS
    }
    total_error_taxonomy = {"preprocessing": 0, "detection": 0, "recognition": 0, "mapping": 0}
    documents_evaluated = 0
    pages_evaluated = 0
    fields_evaluated = 0
    docs_routed_needs_review = 0

    import hashlib
    import tempfile

    prev_session_local = app_db.SessionLocal
    app_db.SessionLocal = SessionLocal

    fixture_backend = _simulated_ocr_backend_factory(candidate_docs) if use_fixture_backend else None
    proc = (
        (lambda j, d: extract_processor(j, d, ocr_backend=fixture_backend))
        if use_fixture_backend
        else extract_processor
    )

    try:
        with tempfile.TemporaryDirectory(prefix="g4t96_bench_store_") as tmp_dir:
            store = app_worker.LocalWriteOnceStore(root=Path(tmp_dir))
            stored_keys: dict[tuple[str, str], str] = {}

            for idx, (name, meta) in enumerate(candidate_docs.items(), 1):
                if fixture_backend is not None:
                    fixture_backend.set_current(meta)

                gt_fields = meta.get("fields", {})
                file_path = Path(meta["_resolved_path"])
                raw_bytes = file_path.read_bytes()
                suffix = file_path.suffix.lower()
                mime = "application/pdf" if suffix == ".pdf" else ("image/png" if suffix == ".png" else "image/jpeg")

                sha = hashlib.sha256(raw_bytes).hexdigest()
                with SessionLocal() as db:
                    # Bind the benchmark tenant to a tax ID evidenced by this invoice.
                    # Prefer buyer, then seller; use a deterministic fallback for fixtures
                    # that intentionally omit both parties.
                    benchmark_tax_id = (
                        str(gt_fields.get("buyer_tax_id") or gt_fields.get("seller_tax_id") or "0401882233")
                    )
                    client = db.scalar(select(Client).where(Client.tax_id == benchmark_tax_id))
                    if client is None:
                        client = Client(name=f"Benchmark Tenant {idx}", tax_id=benchmark_tax_id)
                        db.add(client)
                        db.flush()

                    entity = db.scalar(
                        select(TaxEntity).where(
                            TaxEntity.client_id == client.id,
                            TaxEntity.tax_id == benchmark_tax_id,
                        )
                    )
                    if entity is None:
                        entity = TaxEntity(
                            client_id=client.id,
                            tax_id=benchmark_tax_id,
                            legal_name=f"Benchmark Entity {idx}",
                            is_active=True,
                        )
                        db.add(entity)
                        db.flush()

                    eng = db.scalar(select(Engagement).where(Engagement.client_id == client.id))
                    if eng is None:
                        eng = Engagement(client_id=client.id, code="ENG-BENCH")
                        db.add(eng)
                        db.flush()

                    batch = Batch(
                        client_id=client.id,
                        entity_id=entity.id,
                        engagement_id=getattr(eng, "id", "ENG-BENCH"),
                        created_by="g4t96-benchmark",
                    )
                    db.add(batch)
                    db.flush()

                    cache_key = (client.id, sha)
                    if cache_key not in stored_keys:
                        stored_keys[cache_key] = store.put(client.id, sha, raw_bytes)
                    storage_key = stored_keys[cache_key]

                    doc = Document(
                        client_id=client.id,
                        entity_id=entity.id,
                        batch_id=batch.id,
                        original_name=file_path.name,
                        mime_type=mime,
                        size=len(raw_bytes),
                        sha256=sha,
                        storage_key=storage_key,
                        status="received",
                        uploaded_by="g4t96-benchmark",
                    )
                    db.add(doc)
                    db.flush()

                    job = ProcessingJob(
                        client_id=client.id,
                        document_id=doc.id,
                        job_type="extract",
                        status="queued",
                        attempt_no=1,
                        max_attempts=2,
                        correlation_id=f"bench-{idx}",
                        input_sha256=sha,
                    )
                    db.add(job)
                    db.commit()
                    doc_id = doc.id

                processed_job_id = app_worker.process_one(
                    SessionLocal,
                    store=store,
                    worker_id="g4t96-benchmark-worker",
                    processor=proc,
                )
                assert processed_job_id is not None

                with SessionLocal() as db:
                    run = db.scalar(
                        select(ExtractionRun)
                        .where(ExtractionRun.document_id == doc_id)
                        .order_by(ExtractionRun.started_at.desc())
                    )
                    assert run is not None
                    rows = list(db.scalars(select(ExtractedField).where(ExtractedField.extraction_run_id == run.id)))

                doc_fields = {r.field_name: r for r in rows if r.field_name in ALL_OCR_FIELDS}
                run_meta = run.metadata_json or {}
                gt_fields: dict[str, object] = meta.get("fields", {})

                documents_evaluated += 1
                ocr_pages_meta = run_meta.get("ocr_pages")
                pages_evaluated += len(ocr_pages_meta) if isinstance(ocr_pages_meta, list) else int(ocr_pages_meta or run_meta.get("page_count") or 1)
                if run.status == "needs_review":
                    docs_routed_needs_review += 1

                for field_name, exp_raw in gt_fields.items():
                    if field_name not in stats or field_name == "line_items" or exp_raw is None or isinstance(exp_raw, (list, dict)):
                        continue
                    exp_str = str(exp_raw)
                    st = stats[field_name]
                    st["total_expected"] += 1
                    fields_evaluated += 1

                    pred = doc_fields.get(field_name)
                    if pred is not None and pred.confidence is not None:
                        st["confidences"].append(float(pred.confidence))
                    if pred is None or pred.field_status == "missing":
                        st["missing"] += 1
                    if pred is not None and pred.field_status in {"low_confidence", "conflict", "missing"}:
                        st["routed_needs_review"] += 1

                    is_exact = _exact_match(pred.raw_value if pred else None, exp_str)
                    is_norm = _normalized_match(field_name, pred.normalized_value if pred else None, exp_str)
                    if is_exact:
                        st["exact_match"] += 1
                    if is_norm:
                        st["normalized_match"] += 1
                    else:
                        cat = _classify_error(field_name, pred, run_meta, exp_str, doc_fields)
                        st["errors_by_category"][cat] += 1
                        total_error_taxonomy[cat] += 1
    finally:
        app_db.SessionLocal = prev_session_local

    summary_rows: dict[str, dict] = {}
    for field_name, st in stats.items():
        tot = st["total_expected"]
        confs = st["confidences"]
        summary_rows[field_name] = {
            "total_expected": tot,
            "exact_match": st["exact_match"],
            "exact_match_accuracy": round(st["exact_match"] / tot, 4) if tot else None,
            "normalized_match": st["normalized_match"],
            "normalized_accuracy": round(st["normalized_match"] / tot, 4) if tot else None,
            "routed_needs_review": st["routed_needs_review"],
            "needs_review_rate": round(st["routed_needs_review"] / tot, 4) if tot else None,
            "missing": st["missing"],
            "mean_confidence": round(sum(confs) / len(confs), 4) if confs else None,
            "errors_by_category": st["errors_by_category"],
        }

    group_summary: dict[str, dict] = {}
    for group_name, member_fields in FIELD_GROUPS.items():
        tot = sum(stats[f]["total_expected"] for f in member_fields)
        ex = sum(stats[f]["exact_match"] for f in member_fields)
        nm = sum(stats[f]["normalized_match"] for f in member_fields)
        group_summary[group_name] = {
            "fields": list(member_fields),
            "total_expected": tot,
            "exact_match_accuracy": round(ex / tot, 4) if tot else None,
            "normalized_accuracy": round(nm / tot, 4) if tot else None,
        }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "execution_mode": "worker_e2e_fixture_ocr" if use_fixture_backend else "worker_e2e_tesseract_ocr",
        "ground_truth_path": str(gt_path),
        "governance_note": (
            "OCR confidence thresholds are used exclusively to route uncertain fields/documents "
            "to NEEDS_REVIEW; documents are never auto-approved without Reviewer and Manager sign-off."
        ),
        "needs_review_routing_config": {
            "critical_field_needs_review_below": critical_field_threshold(),
            "other_field_needs_review_below": other_field_threshold(),
            "auto_approve_enabled": False,
        },
        "counts": {
            "documents_evaluated": documents_evaluated,
            "pages_evaluated": pages_evaluated,
            "fields_evaluated": fields_evaluated,
            "documents_routed_needs_review": docs_routed_needs_review,
        },
        "skipped_files": skipped_files,
        "error_taxonomy": total_error_taxonomy,
        "field_groups": group_summary,
        "fields": summary_rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="G4T-96 OCR Field-Level Quality Benchmark (Worker E2E)")
    parser.add_argument("--ground-truth", type=Path, default=DEFAULT_GT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--mode", choices=["auto", "tesseract", "worker-fixture"], default="auto")
    args = parser.parse_args()

    report = run_worker_benchmark(args.ground_truth, mode=args.mode)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    c = report["counts"]
    print(f"=== G4T-96 OCR FIELD BENCHMARK ({report['execution_mode']}) ===")
    print(
        f"Documents: {c['documents_evaluated']} | Pages: {c['pages_evaluated']} | "
        f"Fields: {c['fields_evaluated']} | Routed NEEDS_REVIEW: {c['documents_routed_needs_review']}"
    )
    print(f"{'Group':<22} {'N':>3} {'ExactAcc':>10} {'NormAcc':>10}")
    for gname, grow in report["field_groups"].items():
        if grow["total_expected"] == 0:
            continue
        print(
            f"{gname:<22} {grow['total_expected']:>3} "
            f"{grow['exact_match_accuracy']*100:9.1f}% {grow['normalized_accuracy']*100:9.1f}%"
        )
    print(f"Error taxonomy: {report['error_taxonomy']}")
    print(f"Saved report -> {args.output}")


if __name__ == "__main__":
    main()
