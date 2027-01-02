"""G4T-103: Reviewer sửa từng trường theo ghi chú Requester, kiểm kiểu dữ liệu, lưu vết đầy đủ.

Dùng lại dữ liệu của test G4T-98: `doc_bad` là hóa đơn chuẩn (dataset G4T-42) có tổng thanh toán lệch 100.000 đồng.
"""
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.domain_models import AuditLog, ExtractedField, FieldValidation
from app.field_types import field_kind, normalize_correction, InvalidValue
from tests.authz_world import bearer
from tests.test_review_workflow import _field_id, world  # noqa: F401  (fixture dùng chung)


def _triage_invalid(api, w, issues):
    r = api.post(f"/batches/{w['batch_a1']}/documents/{w['doc_bad']}/triage", headers=bearer("req-a"),
                 json={"decision": "INVALID", "field_issues": [{"field_name": n, "reason": r} for n, r in issues]})
    assert r.status_code == 200, r.text


def _patch(api, w, name, value, reason="Đối chiếu bản gốc", user="rev-a"):
    field_id = _field_id(api, "rev-a", w["doc_bad"], name)
    return field_id, api.patch(f"/documents/{w['doc_bad']}/fields/{field_id}", headers=bearer(user),
                               json={"value": value, "reason": reason})


def test_reviewer_sees_requester_note_per_field(api, world):
    _triage_invalid(api, world, [("gross_total", "Tổng thanh toán lệch bản giấy"),
                                 ("issue_date", "Ngày lập phải là 05/03")])
    body = api.get(f"/documents/{world['doc_bad']}/review", headers=bearer("rev-a")).json()
    assert body["flagged_fields"] == ["gross_total", "issue_date"]
    by_name = {f["field_name"]: f for f in body["fields"]}
    assert by_name["gross_total"]["requester_issue"] == "Tổng thanh toán lệch bản giấy"
    assert by_name["issue_date"]["requester_issue"] == "Ngày lập phải là 05/03"
    assert by_name["seller_name"]["requester_issue"] is None
    [note] = body["requester_notes"]
    assert (note["source"], note["actor"]) == ("triage", "req-a") and "gross_total" in note["note"]
    assert (by_name["gross_total"]["value_kind"], by_name["issue_date"]["value_kind"]) == ("decimal", "date")


def test_each_field_saved_independently_with_full_trace(api, world):
    w = world
    _triage_invalid(api, w, [("gross_total", "Tổng tiền sai")])
    gross_id, r = _patch(api, w, "gross_total", "49.500.000", reason="Bản gốc ghi 49.500.000")
    assert r.status_code == 200, r.text
    seller_id, r = _patch(api, w, "seller_name", "  Công ty TNHH Thăng Long  ", reason="Sửa chính tả tên")
    assert r.status_code == 200, r.text
    fields = {f["field_name"]: f for f in r.json()["fields"]}
    gross = fields["gross_total"]
    assert (gross["original_value"], gross["raw_value"]) == ("49600000", "49600000")  # giữ nguyên trích xuất
    assert (gross["corrected_value"], gross["effective_value"]) == ("49500000", "49500000")  # chuẩn hóa số VN
    assert (gross["correction_reason"], gross["corrected_by"]) == ("Bản gốc ghi 49.500.000", "rev-a")
    assert gross["corrected_at"]
    # Sửa trường thứ hai không đụng trường thứ nhất
    assert fields["seller_name"]["corrected_value"] == "Công ty TNHH Thăng Long"
    assert fields["seller_name"]["correction_reason"] == "Sửa chính tả tên"
    with SessionLocal() as db:
        g = db.get(ExtractedField, gross_id)
        assert (g.raw_value, g.normalized_value, g.corrected_value) == ("49600000", "49600000", "49500000")
        # Quy tắc nghiệp vụ chạy lại sau khi sửa: tổng tiền khớp nên không còn lỗi chặn
        latest = db.scalar(select(FieldValidation.revision).where(FieldValidation.extracted_field_id == gross_id)
                           .order_by(FieldValidation.revision.desc()).limit(1))
    assert latest == max(v["revision"] for v in r.json()["validations"]) and latest >= 2
    assert r.json()["blocking"] == []
    history = [(c["field_name"], c["old_value"], c["new_value"], c["reason"]) for c in r.json()["changes"]]
    assert ("gross_total", "49600000", "49500000", "Bản gốc ghi 49.500.000") in history

    # Bỏ lần sửa: quay về giá trị trích xuất, xóa lý do, lịch sử vẫn còn
    _, r = _patch(api, w, "gross_total", None, reason="Nhầm, giữ giá trị trích xuất")
    gross = next(f for f in r.json()["fields"] if f["field_name"] == "gross_total")
    assert (gross["corrected_value"], gross["correction_reason"], gross["effective_value"]) == (None, None, "49600000")
    assert len([c for c in r.json()["changes"] if c["field_name"] == "gross_total"]) == 2


@pytest.mark.parametrize("name, value", [
    ("gross_total", "bốn mươi triệu"), ("gross_total", "-5000"), ("gross_total", "1,2,3"),
    ("issue_date", "2026-02-30"), ("issue_date", "hôm qua"), ("seller_tax_id", "01088776"),
    ("invoice_number", "HD-0045"), ("invoice_series", "ABC"), ("seller_name", "   "),
])
def test_wrong_type_is_rejected_before_saving(api, world, name, value):
    _triage_invalid(api, world, [("gross_total", "Tổng tiền sai")])
    field_id, r = _patch(api, world, name, value)
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["error_code"] == "invalid_field_value" and body["details"]["field_name"] == name
    assert body["details"]["expected"]
    with SessionLocal() as db:
        assert db.get(ExtractedField, field_id).corrected_value is None
        denied = db.scalars(select(AuditLog).where(AuditLog.entity_id == world["doc_bad"],
                                                   AuditLog.action == "field_corrected")).all()
    assert [(a.actor, a.after_data["outcome"], a.after_data["error_code"]) for a in denied] == [
        ("rev-a", "conflict", "invalid_field_value")]
    assert value not in str([a.after_data for a in denied])  # không ghi giá trị vào audit


def test_business_rule_still_checked_after_type_passes(api, world):
    """Đúng kiểu nhưng sai nghiệp vụ (ngày lập ở tương lai) vẫn được lưu và bị G4T-29 chặn."""
    _triage_invalid(api, world, [("issue_date", "Ngày sai")])
    _, r = _patch(api, world, "issue_date", "01/01/2099", reason="Thử")
    assert r.status_code == 200, r.text
    issue = next(f for f in r.json()["fields"] if f["field_name"] == "issue_date")
    assert issue["corrected_value"] == "2099-01-01"
    assert "issue_date_not_future" in r.json()["blocking"] and r.json()["can_submit_to_manager"] is False


@pytest.mark.parametrize("user, status", [("req-a", 403), ("mgr-a", 403), ("rev-a-e2", 404), ("mgr-b", 404),
                                          ])
def test_only_reviewer_of_engagement_corrects(api, world, user, status):
    _triage_invalid(api, world, [("gross_total", "Tổng tiền sai")])
    field_id, r = _patch(api, world, "gross_total", "49500000", user=user)
    assert r.status_code == status
    with SessionLocal() as db:
        f = db.get(ExtractedField, field_id)
        assert (f.corrected_value, f.correction_reason) == (None, None)


def test_type_rules_unit():
    assert normalize_correction("gross_total", "1.250.000,50") == "1250000.50"
    assert normalize_correction("tax_breakdown[0].net_amount", "1,250,000") == "1250000"
    assert normalize_correction("issue_date", "5/3/2026") == "2026-03-05"
    assert normalize_correction("buyer_tax_id", "0108877665 - 001".replace(" - ", "-")) == "0108877665-001"
    assert normalize_correction("invoice_series", "1c26taa") == "1C26TAA"
    assert field_kind("tax_breakdown[2].rate") == "code" and field_kind("seller_address") == "text"
    with pytest.raises(InvalidValue):
        normalize_correction("exchange_rate", "abc")


def test_non_invoice_series_can_be_confirmed_without_relaxing_invoice_validation():
    from app.field_types import InvalidValue, normalize_correction
    assert normalize_correction("invoice_series", "CT26AA", document_type="pit_withholding") == "CT26AA"
    assert normalize_correction("invoice_series", "C1-02/NS", document_type="state_budget_payment") == "C1-02/NS"
    with pytest.raises(InvalidValue):
        normalize_correction("invoice_series", "CT26AA", document_type="tax_invoice")
    with pytest.raises(InvalidValue):
        normalize_correction("related_invoice_series", "CT26AA", document_type="pit_withholding")
