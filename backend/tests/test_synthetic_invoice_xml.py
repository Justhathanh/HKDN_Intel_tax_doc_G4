import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import jobs
from app.db import SessionLocal
from app.domain_models import ExtractedField, ExtractionRun, TaxEntity
from app.main import store
from app.ownership import OwnershipCheckError, verify_invoice_ownership
from app.models import Document, ProcessingJob
from app.states import State
from app.worker import process_one
from app.xml_parser import XmlParseError, parse_invoice_xml


SYNTHETIC_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<SyntheticTaxDocument formatVersion="1.0" schemaStatus="unverified" synthetic="true">
  <DocumentId>dataset-test-001</DocumentId>
  <DocumentType>vat_invoice</DocumentType>
  <IssueDate>2026-12-20</IssueDate>
  <Parties>
    <Seller><name>CONG TY BAN HANG</name><tax_code>0101234567</tax_code><address>Ha Noi</address></Seller>
    <Buyer><name>CONG TY MUA HANG</name><tax_code>9901111222</tax_code><address>Ho Chi Minh</address></Buyer>
    <Recipient><name>KHO NHAN HANG</name><tax_code>9909999888</tax_code><address>Thu Duc</address></Recipient>
  </Parties>
  <DocumentIdentity><form_number>1</form_number><series>C26TAA</series><invoice_number>00000123</invoice_number></DocumentIdentity>
  <LineItems><Line><name>Dich vu kiem thu</name><quantity>1</quantity><amount>1000</amount></Line></LineItems>
  <Totals><subtotal>1000</subtotal><vat_total>80</vat_total><grand_total>1080</grand_total></Totals>
</SyntheticTaxDocument>
"""

ISSUER_RECIPIENT_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<SyntheticTaxDocument formatVersion="1.0" schemaStatus="unverified" synthetic="true">
  <DocumentType>sales_invoice</DocumentType>
  <IssueDate>2026-12-20</IssueDate>
  <Parties>
    <Issuer><name>CONG TY PHAT HANH</name><tax_code>0101234567</tax_code></Issuer>
    <Recipient><name>CONG TY NHAN HOA DON</name><tax_code>9901111222</tax_code></Recipient>
  </Parties>
  <DocumentIdentity><invoice_number>00000999</invoice_number></DocumentIdentity>
  <Totals><total_amount>1080</total_amount></Totals>
</SyntheticTaxDocument>
"""


def _client_and_batch(api, tax_id="9901111222", user="synthetic.invoice.tester"):
    headers = {"X-User": user}
    client_response = api.post(
        "/clients",
        json={"name": "Synthetic invoice client", "tax_id": tax_id},
        headers=headers,
    )
    assert client_response.status_code == 201
    client_id = client_response.json()["id"]
    headers["X-Client-Ids"] = client_id
    batch_response = api.post(
        "/batches",
        json={"client_id": client_id, "engagement_id": "ENG-SYNTHETIC"},
        headers=headers,
    )
    assert batch_response.status_code == 201
    return client_id, batch_response.json()["id"], headers


def test_synthetic_generator_xml_keeps_buyer_and_recipient_separate():
    result = parse_invoice_xml(SYNTHETIC_XML, "9901111222", document_id="doc-1", job_id="job-1")
    assert result.mapping_version == "thtax-synthetic-internal-v1"
    assert result.field("buyer_tax_id").normalized_value == "9901111222"
    assert result.field("recipient_tax_id").normalized_value == "9909999888"
    assert result.field("direction").normalized_value == "incoming"
    assert result.field("invoice_number").raw_value == "00000123"
    assert result.field("gross_total").normalized_value == "1080"


def test_synthetic_issuer_recipient_contract_maps_recipient_to_buyer():
    result = parse_invoice_xml(ISSUER_RECIPIENT_XML, "9901111222")
    assert result.field("seller_tax_id").normalized_value == "0101234567"
    assert result.field("buyer_tax_id").normalized_value == "9901111222"
    assert result.field("direction").normalized_value == "incoming"


def test_adjustment_scenario_xml_extracts_adjusted_invoice_and_reference():
    adjusted = ISSUER_RECIPIENT_XML.replace(
        b"<DocumentType>sales_invoice</DocumentType>",
        b"<DocumentType>adjustment_invoice</DocumentType>",
    ).replace(
        b"<Totals>",
        b"<Metadata><reference_invoice_number>00000998</reference_invoice_number>"
        b"<reference_series>C26TAA</reference_series></Metadata><Totals>",
    )
    scenario = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        + b'<SyntheticAdjustmentScenario formatVersion="1.0" schemaStatus="unverified" synthetic="true">'
        + b'<ScenarioId>scenario-001</ScenarioId><ScenarioType>adjustment_invoice</ScenarioType>'
        + b'<Root>' + ISSUER_RECIPIENT_XML + b'</Root>'
        + b'<Adjusted>' + adjusted + b'</Adjusted>'
        + b'</SyntheticAdjustmentScenario>'
    )
    result = parse_invoice_xml(scenario, "9901111222")
    assert result.mapping_version == "thtax-synthetic-internal-v1"
    assert result.field("invoice_number").raw_value == "00000999"
    assert result.field("related_invoice_number").raw_value == "00000998"
    assert result.field("buyer_tax_id").normalized_value == "9901111222"


def test_synthetic_parser_rejects_non_invoice_documents():
    data = SYNTHETIC_XML.replace(b"<DocumentType>vat_invoice</DocumentType>", b"<DocumentType>tax_notice</DocumentType>")
    try:
        parse_invoice_xml(data, "9901111222")
    except XmlParseError as exc:
        assert exc.code == "xml_unsupported_variant"
    else:
        raise AssertionError("non-invoice synthetic XML must not be parsed as an invoice")


def test_dataset_generator_xml_upload_reaches_extraction_and_preserves_recipient(api):
    client_id, batch_id, headers = _client_and_batch(api)
    uploaded = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        files={"file": ("dataset_invoice.xml", SYNTHETIC_XML, "application/xml")},
    )
    assert uploaded.status_code == 201
    document_id = uploaded.json()["document_id"]

    job_id = process_one(SessionLocal, store, worker_id="synthetic-xml-test-worker")
    assert job_id is not None

    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        document = db.get(Document, document_id)
        run = db.scalar(select(ExtractionRun).where(
            ExtractionRun.document_id == document_id,
            ExtractionRun.job_id == job_id,
        ))
        assert job.status == jobs.JobStatus.SUCCEEDED
        assert document.status == State.NEEDS_REVIEW
        assert run is not None
        fields = {
            field.field_name: field.normalized_value
            for field in db.scalars(
                select(ExtractedField).where(ExtractedField.extraction_run_id == run.id)
            ).all()
        }
        assert fields["buyer_tax_id"] == "9901111222"
        assert fields["recipient_tax_id"] == "9909999888"
        assert fields["seller_tax_id"] == "0101234567"


def test_same_bytes_under_two_tax_entities_create_separate_documents(api):
    client_id, _, headers = _client_and_batch(api, tax_id="9901111222", user="multi-entity.tester")
    with SessionLocal() as db:
        first_entity = db.scalar(select(TaxEntity).where(
            TaxEntity.client_id == client_id,
            TaxEntity.tax_id == "9901111222",
        ))
        second_entity = TaxEntity(
            client_id=client_id,
            tax_id="9902222333",
            legal_name="SECOND LEGAL ENTITY",
            is_active=True,
        )
        db.add(second_entity)
        db.commit()
        first_entity_id = first_entity.id
        second_entity_id = second_entity.id

    batch_ids = []
    for entity_id in (first_entity_id, second_entity_id):
        response = api.post(
            "/batches",
            headers=headers,
            json={
                "client_id": client_id,
                "engagement_id": "ENG-SYNTHETIC",
                "entity_id": entity_id,
            },
        )
        assert response.status_code == 201
        batch_ids.append(response.json()["id"])

    doc_ids = []
    for index, batch_id in enumerate(batch_ids):
        response = api.post(
            f"/batches/{batch_id}/documents",
            headers={**headers, "Idempotency-Key": f"entity-scope-{index}-{uuid.uuid4()}"},
            files={"file": ("same_invoice.xml", SYNTHETIC_XML, "application/xml")},
        )
        assert response.status_code == 201
        doc_ids.append(response.json()["document_id"])

    assert doc_ids[0] != doc_ids[1]
    with SessionLocal() as db:
        docs = [db.get(Document, item) for item in doc_ids]
        assert docs[0].sha256 == docs[1].sha256
        assert docs[0].entity_id != docs[1].entity_id


def test_reupload_requeues_quarantined_document_after_parser_fix(api):
    _, batch_id, headers = _client_and_batch(api, user="reprocess.synthetic.tester")
    first = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        files={"file": ("retry_invoice.xml", SYNTHETIC_XML, "application/xml")},
    )
    assert first.status_code == 201
    document_id = first.json()["document_id"]

    with SessionLocal() as db:
        document = db.get(Document, document_id)
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.document_id == document_id))
        job.status = jobs.JobStatus.DEAD_LETTER
        job.error_code = "client_tax_id_unverified"
        job.error_retryable = False
        document.status = State.QUARANTINED
        db.commit()

    second = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        files={"file": ("retry_invoice_again.xml", SYNTHETIC_XML, "application/xml")},
    )
    assert second.status_code == 200
    assert second.json()["document_id"] == document_id
    assert second.json()["outcome"] == "accepted"
    assert second.json()["duplicate"] is True

    with SessionLocal() as db:
        document = db.get(Document, document_id)
        all_jobs = db.scalars(select(ProcessingJob).where(
            ProcessingJob.document_id == document_id
        ).order_by(ProcessingJob.attempt_no)).all()
        assert document.status == State.PROCESSING
        assert len(all_jobs) == 2
        assert all_jobs[-1].status == jobs.JobStatus.QUEUED


def test_reupload_refreshes_untriaged_extraction_instead_of_showing_stale_fields(api):
    _, batch_id, headers = _client_and_batch(api, user="refresh.synthetic.tester")
    first = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        files={"file": ("old_parser_invoice.xml", SYNTHETIC_XML, "application/xml")},
    )
    assert first.status_code == 201
    document_id = first.json()["document_id"]

    with SessionLocal() as db:
        document = db.get(Document, document_id)
        job = db.scalar(select(ProcessingJob).where(ProcessingJob.document_id == document_id))
        job.status = jobs.JobStatus.SUCCEEDED
        job.processor_version = "xml-parser 0.3.0"
        document.status = State.NEEDS_REVIEW
        document.triage_decision = None
        document.review_status = None
        db.commit()

    refreshed = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        files={"file": ("same_invoice_reprocessed.xml", SYNTHETIC_XML, "application/xml")},
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["document_id"] == document_id
    assert refreshed.json()["outcome"] == "accepted"

    with SessionLocal() as db:
        document = db.get(Document, document_id)
        attempts = db.scalars(select(ProcessingJob).where(
            ProcessingJob.document_id == document_id
        ).order_by(ProcessingJob.attempt_no)).all()
        assert document.status == State.PROCESSING
        assert len(attempts) == 2
        assert attempts[-1].status == jobs.JobStatus.QUEUED


def test_exact_ocr_mst_can_verify_ownership_but_remains_needs_review(api):
    _, batch_id, headers = _client_and_batch(api, user="ocr-ownership-threshold.tester")
    uploaded = api.post(
        f"/batches/{batch_id}/documents",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        files={"file": ("ocr_gate_invoice.xml", SYNTHETIC_XML, "application/xml")},
    )
    assert uploaded.status_code == 201
    document_id = uploaded.json()["document_id"]

    with SessionLocal() as db:
        document = db.get(Document, document_id)
        borderline = SimpleNamespace(
            field_name="buyer_tax_id",
            normalized_value="9901111222",
            raw_value="9901111222",
            field_status="needs_review",
            extraction_method="ocr",
            confidence=0.92,
        )
        verdict = verify_invoice_ownership(db, document, [borderline])
        assert verdict.status == "VERIFIED"

        low_confidence = SimpleNamespace(
            field_name="buyer_tax_id",
            normalized_value="9901111222",
            raw_value="9901111222",
            field_status="needs_review",
            extraction_method="ocr",
            confidence=0.89,
        )
        with pytest.raises(OwnershipCheckError):
            verify_invoice_ownership(db, document, [low_confidence])
