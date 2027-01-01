from datetime import date
from decimal import Decimal
import hashlib
import pytest

from app.auth import issue_dev_token
from app.db import SessionLocal
from app.domain_models import ExtractedField, ExtractionRun, SystemAuditLog, TaxEntity, TaxRuleVersion
from app.errors import ApiError
from app.main import store
from app.models import (
    Batch,
    Client,
    Document,
    Engagement,
    Submission,
    UserAccount,
    UserEngagementRole,
    UserSystemRole,
)
from app.tax_intelligence_api import _invoice_key, parse_ledger_csv


def _headers(user_id):
    with SessionLocal() as db:
        if db.get(UserAccount, user_id) is None:
            db.add(UserAccount(user_id=user_id, display_name=user_id, is_active=True))
            db.commit()
    return {"Authorization": f"Bearer {issue_dev_token(user_id)}"}


def test_parse_ledger_csv_reads_vietnamese_number_format():
    csv_data = (
        "\ufefftax_id,invoice_number,invoice_series,issue_date,net_amount,vat_amount,gross_amount\n"
        "0101234567,0000123,1C26TAA,2026-05-10,\"1.000.000,00\",\"100.000,00\",\"1.100.000,00\"\n"
    ).encode("utf-8")

    rows = parse_ledger_csv(csv_data)

    assert len(rows) == 1
    assert _invoice_key(
        rows[0]["tax_id"], rows[0]["invoice_series"], rows[0]["invoice_number"], rows[0]["issue_date"]
    ) == ("0101234567", "1C26TAA", "123", date(2026, 5, 10))
    assert rows[0]["net_amount"] == Decimal("1000000.00")
    assert rows[0]["vat_amount"] == Decimal("100000.00")
    assert rows[0]["gross_amount"] == Decimal("1100000.00")


@pytest.mark.parametrize(
    "csv_data",
    [
        b"tax_id,invoice_number\n0101234567,12\n",
        b"tax_id,invoice_number,invoice_series,issue_date,net_amount,vat_amount,gross_amount\n"
        b"0101234567,12,1C26TAA,not-a-date,100,10,110\n",
        b"tax_id,invoice_number,invoice_series,issue_date,net_amount,vat_amount,gross_amount\n"
        b"0101234567,12,1C26TAA,2026-05-10,not-money,10,110\n",
    ],
)
def test_parse_ledger_csv_rejects_invalid_rows(csv_data):
    with pytest.raises(ApiError) as err:
        parse_ledger_csv(csv_data)

    assert err.value.code == "invalid_ledger"


def test_rule_versions_are_admin_managed_and_selected_by_effective_date(api, monkeypatch):
    monkeypatch.setenv("AUTH_USER_CLAIM", "sub")
    admin_headers = _headers("tax-rule-admin")
    with SessionLocal() as db:
        db.add(UserSystemRole(
            user_id="tax-rule-admin",
            role="administrator",
            granted_by="test",
        ))
        db.commit()

    response = api.get("/tax-intelligence/rule-versions?as_of=2026-05-01", headers=admin_headers)

    assert response.status_code == 200
    assert response.json()["active"]["version"] == "baseline-1"

    created = api.post(
        "/tax-intelligence/rule-versions",
        headers=admin_headers,
        json={
            "version": "demo-2026-06",
            "effective_from": "2026-06-01",
            "source_url": "https://example.gov.vn/rule",
            "note": "Bộ quy tắc kiểm tra nội bộ.",
            "settings": {
                "low_confidence_threshold": 0.8,
                "check_duplicates": True,
                "check_validation": True,
                "check_invoice_chain": True,
            },
        },
    )

    assert created.status_code == 201
    assert created.json()["version"] == "demo-2026-06"

    selected = api.get("/tax-intelligence/rule-versions?as_of=2026-06-01", headers=admin_headers)

    assert selected.status_code == 200
    assert selected.json()["active"]["version"] == "demo-2026-06"
    with SessionLocal() as db:
        saved = db.query(TaxRuleVersion).filter_by(version="demo-2026-06").one()
        assert saved.settings["low_confidence_threshold"] == 0.8
        assert db.query(SystemAuditLog).filter_by(action="tax_rule_version_created").count() == 1


def test_non_admin_cannot_create_rule_version(api, monkeypatch):
    monkeypatch.setenv("AUTH_USER_CLAIM", "sub")
    response = api.post(
        "/tax-intelligence/rule-versions",
        headers=_headers("tax-rule-user"),
        json={
            "version": "blocked",
            "effective_from": "2026-06-01",
            "source_url": "https://example.gov.vn/rule",
            "note": "Không có quyền.",
            "settings": {
                "low_confidence_threshold": 0.75,
                "check_duplicates": True,
                "check_validation": True,
                "check_invoice_chain": True,
            },
        },
    )

    assert response.status_code == 403


def test_reconciliation_saves_findings_and_matches_invoice_in_scope(api, monkeypatch):
    monkeypatch.setenv("AUTH_USER_CLAIM", "sub")
    client_id = "client-tax-test"
    entity_id = "entity-tax-test"
    batch_id = "batch-tax-test"
    document_id = "document-tax-test"
    user_id = "tax-reconcile-manager"
    requester_id = "tax-reconcile-requester"
    original = b"<invoice/>"
    original_hash = hashlib.sha256(original).hexdigest()
    original_key = store.put(client_id, original_hash, original)

    with SessionLocal() as db:
        db.add(Client(id=client_id, name="Khách hàng kiểm thử", tax_id="0101234567"))
        db.flush()
        db.add(TaxEntity(id=entity_id, client_id=client_id, tax_id="0101234567",
                         legal_name="Khách hàng kiểm thử", is_active=True))
        db.add(Engagement(client_id=client_id, code="eng-tax-test"))
        db.add(UserAccount(user_id=user_id, display_name=user_id, is_active=True))
        db.add(UserAccount(user_id=requester_id, display_name=requester_id, is_active=True))
        db.flush()
        db.add(UserEngagementRole(
            user_id=user_id,
            client_id=client_id,
            engagement_id="eng-tax-test",
            role="engagement_manager",
            granted_by="test",
        ))
        db.add(UserEngagementRole(
            user_id=requester_id,
            client_id=client_id,
            engagement_id="eng-tax-test",
            role="requester",
            granted_by="test",
        ))
        db.add(Batch(
            id=batch_id,
            client_id=client_id,
            entity_id=entity_id,
            engagement_id="eng-tax-test",
            created_by=user_id,
        ))
        db.flush()
        db.add(Document(
            id=document_id,
            client_id=client_id,
            entity_id=entity_id,
            batch_id=batch_id,
            original_name="hoa-don.xml",
            mime_type="application/xml",
            size=1,
            page_count=None,
            sha256=original_hash,
            storage_key=original_key,
            status="received",
            uploaded_by=user_id,
        ))
        db.flush()
        db.add(Submission(
            id="submission-tax-test",
            client_id=client_id,
            entity_id=entity_id,
            batch_id=batch_id,
            document_id=document_id,
            idempotency_key="key-tax-test",
            file_name="hoa-don.xml",
            sha256=original_hash,
            size=1,
            channel="browser",
            actor=user_id,
            outcome="accepted",
        ))
        run = ExtractionRun(
            client_id=client_id,
            document_id=document_id,
            extractor_name="test-xml",
            extractor_version="1",
            status="succeeded",
        )
        db.add(run)
        db.flush()
        values = {
            "seller_tax_id": "0101234567",
            "invoice_number": "123",
            "invoice_series": "1C26TAA",
            "issue_date": "2026-05-10",
            "net_total": "1000000.00",
            "tax_total": "100000.00",
            "gross_total": "1100000.00",
        }
        for field_name, value in values.items():
            db.add(ExtractedField(
                extraction_run_id=run.id,
                field_name=field_name,
                raw_value=value,
                normalized_value=value,
                confidence=None,
                source_anchor={"path": field_name},
                field_status="present",
                extraction_method="xml",
            ))
        db.commit()

    ledger = (
        "tax_id,invoice_number,invoice_series,issue_date,net_amount,vat_amount,gross_amount\n"
        "0101234567,123,1C26TAA,2026-05-10,\"1.000.000,00\",\"200.000,00\",\"1.200.000,00\"\n"
        "0101234567,123,1C26TAA,2026-05-10,\"1.000.000,00\",\"200.000,00\",\"1.200.000,00\"\n"
        "0101234567,999,1C26TAA,2026-05-15,100000,10000,110000\n"
    ).encode("utf-8")
    response = api.post(
        "/tax-intelligence/reconciliations",
        headers=_headers(user_id),
        data={"batch_id": batch_id, "period": "2026-05"},
        files={"ledger_file": ("bang-ke.csv", ledger, "text/csv")},
    )

    assert response.status_code == 201, response.text
    result = response.json()
    assert result["summary"]["matched_invoices"] == 1
    assert result["summary"]["ledger_rows"] == 3
    codes = {item["code"] for item in result["findings"]}
    assert {"amount_mismatch", "ledger_duplicate", "missing_in_system"} <= codes

    detail = api.get(
        f"/tax-intelligence/reconciliations/{result['id']}",
        headers=_headers(user_id),
    )
    assert detail.status_code == 200
    assert detail.json()["rule"]["version"] == "baseline-1"
    evidence = api.get(
        f"/tax-intelligence/reconciliations/{result['id']}/evidence",
        headers=_headers(user_id),
    )
    assert evidence.status_code == 200
    assert evidence.json()["documents"][0]["original"]["integrity"] == "verified"
    assert len(evidence.json()["documents"][0]["fields"]) == len(values)

    hidden = api.get(
        f"/tax-intelligence/reconciliations/{result['id']}",
        headers=_headers(requester_id),
    )
    assert hidden.status_code == 404
