"""Regression: cross-tenant invoices are rejected before extracted content is persisted."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import main
from app.db import SessionLocal
from app.domain_models import ExtractedField, ExtractionRun, TaxEntity
from app.jobs import JobError
from app.models import Document, Submission
from app.ownership import assert_invoice_ownership
from app import extraction
from app.extraction import _requires_invoice_ownership
from app.worker import process_one
from tests.authz_world import INVOICE_2, bearer, build_world, invoice, upload


def test_invoice_for_another_tax_entity_leaves_no_tenant_visible_record(api):
    world = build_world(api)
    response = upload(api, "req-a", world["batch_a1"], INVOICE_2, invoice(INVOICE_2))
    assert response.status_code == 201, response.text
    document_id = response.json()["document_id"]

    assert process_one(SessionLocal, main.store, worker_id="w-ownership") is not None

    with SessionLocal() as db:
        document = db.get(Document, document_id)
        assert document.status == "rejected"
        assert db.scalar(select(Submission.id).where(Submission.document_id == document_id)) is None
        assert db.scalar(select(ExtractionRun.id).where(ExtractionRun.document_id == document_id)) is None
        assert db.scalar(select(ExtractedField.id).where(ExtractedField.extraction_run_id.in_(
            select(ExtractionRun.id).where(ExtractionRun.document_id == document_id)
        ))) is None

    # Manifest/history APIs cannot reveal the filename or document after the ownership rejection.
    manifest = api.get(f"/batches/{world['batch_a1']}/manifest", headers=bearer("req-a"))
    assert manifest.status_code == 200
    assert document_id not in manifest.text and INVOICE_2 not in manifest.text
    assert api.get(f"/documents/{document_id}", headers=bearer("req-a")).status_code == 404

def test_conflicting_mst_evidence_is_preserved_for_review_not_rejected(api):
    world = build_world(api)
    with SessionLocal() as db:
        document = db.get(Document, world["doc_req_a"])
        entity = db.get(TaxEntity, document.entity_id)
        matching = SimpleNamespace(field_status="present", normalized_value=entity.tax_id, confidence=None)
        conflicting = SimpleNamespace(field_status="present", normalized_value="9999999999", confidence=None)
        buyer = SimpleNamespace(field_status="present", normalized_value="0109988776", confidence=None)

        # Conflicting evidence is ambiguous; parser field-conflict validation keeps it
        # out of approval/export, but must not erase the document from the Requester view.
        assert_invoice_ownership(db, document, [matching, conflicting], [buyer])


@pytest.mark.parametrize("document_type", [
    "fee_receipt",
    "state_budget_payment",
    "tax_notice",
    "pit_withholding",
    "unknown",
    "MIXED",
])
def test_non_invoice_document_types_do_not_run_invoice_ownership_gate(document_type):
    assert _requires_invoice_ownership(document_type) is False


@pytest.mark.parametrize("document_type", [
    "tax_invoice",
    "sales_invoice",
    "adjustment_invoice",
    "replacement_invoice",
])
def test_invoice_document_types_run_invoice_ownership_gate(document_type):
    assert _requires_invoice_ownership(document_type) is True



@pytest.mark.parametrize(
    ("document_type", "ownership_expected"),
    [
        ("fee_receipt", False),
        ("state_budget_payment", False),
        ("tax_notice", False),
        ("pit_withholding", False),
        ("unknown", False),
        ("MIXED", False),
        ("tax_invoice", True),
        ("sales_invoice", True),
        ("adjustment_invoice", True),
        ("replacement_invoice", True),
    ],
)
def test_pdf_applies_ownership_gate_only_after_invoice_classification(
    monkeypatch, document_type, ownership_expected
):
    page = SimpleNamespace(has_text_layer=True, text="sample", page_number=1)
    pdf_result = SimpleNamespace(pages=[page], ocr_pages=[])
    parsed = SimpleNamespace(
        document_type=document_type,
        field=lambda _name: None,
    )
    ownership_calls = []

    monkeypatch.setattr(extraction, "extract_pdf_text", lambda _data: pdf_result)
    monkeypatch.setattr(extraction, "parse_invoice_pdf_text_results", lambda _pages: parsed)
    monkeypatch.setattr(extraction, "save_pdf_text_result", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        extraction,
        "assert_invoice_ownership",
        lambda *_args, **_kwargs: ownership_calls.append(True),
    )

    extraction._process_pdf(
        db=None,
        job=None,
        document=SimpleNamespace(entity_id="entity-a"),
        data=b"%PDF-test",
    )

    assert bool(ownership_calls) is ownership_expected
