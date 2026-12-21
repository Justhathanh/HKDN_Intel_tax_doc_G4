import io
import json
from pathlib import Path
from PIL import Image

from app.ocr_invoice_parser import ALL_OCR_FIELDS
from scripts.benchmark_ocr_fields import DEFAULT_GT, run_worker_benchmark


def test_g4t96_worker_benchmark_against_ground_truth():
    report = run_worker_benchmark(DEFAULT_GT, mode="worker-fixture")
    assert report["counts"]["documents_evaluated"] >= 4
    assert report["counts"]["pages_evaluated"] >= 4
    assert report["counts"]["fields_evaluated"] >= 12
    assert report["needs_review_routing_config"]["auto_approve_enabled"] is False
    for field_name, metrics in report["fields"].items():
        if metrics["total_expected"] > 0:
            assert metrics["normalized_accuracy"] == 1.0, f"{field_name}: {metrics}"


def test_g4t96_worker_benchmark_all_groups_and_no_auto_approve(tmp_path: Path):
    img_path = tmp_path / "synthetic_invoice.png"
    buf = io.BytesIO()
    Image.new("RGB", (600, 400), color="white").save(buf, format="PNG")
    img_path.write_bytes(buf.getvalue())

    sample_gt = {
        "files": {
            "synthetic_invoice.png": {
                "relative_path": "synthetic_invoice.png",
                "fields": {
                    "invoice_form": "1/001",
                    "invoice_series": "K26TAA",
                    "invoice_number": "00012345",
                    "issue_date": "2026-11-25",
                    "currency": "VND",
                    "seller_name": "CÔNG TY TNHH CÔNG NGHỆ THTAX",
                    "seller_tax_id": "0312345678",
                    "seller_address": "123 Nguyễn Huệ, Quận 1, TP.HCM",
                    "buyer_name": "CÔNG TY CỔ PHẦN MINH ANH",
                    "buyer_tax_id": "0109876543-001",
                    "buyer_address": "45 Lê Lợi, Hà Nội",
                    "vat_rate": "10%",
                    "net_total": "10000000",
                    "tax_total": "1000000",
                    "gross_total": "11000000",
                    "tax_authority_code": "M1-26-ABCD1234567890",
                },
            }
        }
    }
    gt_file = tmp_path / "ground_truth.json"
    gt_file.write_text(json.dumps(sample_gt, ensure_ascii=False), encoding="utf-8")

    report = run_worker_benchmark(gt_file, mode="worker-fixture")
    assert report["counts"]["documents_evaluated"] == 1
    assert report["counts"]["pages_evaluated"] == 1
    assert report["counts"]["fields_evaluated"] == 16
    assert set(report["error_taxonomy"].keys()) == {"preprocessing", "detection", "recognition", "mapping"}
    for grp in ("seller_buyer_name", "tax_code", "address", "invoice_number", "date", "amounts"):
        assert report["field_groups"][grp]["normalized_accuracy"] == 1.0, report["field_groups"][grp]


    for field_name in ALL_OCR_FIELDS:
        metrics = report["fields"][field_name]

        if metrics["total_expected"] == 0:
            continue

        assert metrics["normalized_accuracy"] == 1.0, (
            f"{field_name}: {metrics}"
        )
