import test from "node:test";
import assert from "node:assert/strict";
import { classificationView, getClassification } from "../src/pages/DocumentDetail/classification.js";

// Test data only; never imported by production code.
const result = {
  document_type: "INVOICE",
  classification_status: "classified",
  confidence: 0.95,
  reason: "Matched keywords",
  target_state: "needs_review",
  allow_extraction: true,
};

for (const [type, expected] of Object.entries({
  INVOICE: "Hóa đơn",
  TAX_NOTICE: "Thông báo thuế",
  TAX_PAYMENT_RECEIPT: "Giấy nộp tiền / biên lai thuế",
  UNKNOWN: "Không xác định",
  MIXED: "Nhiều loại chứng từ",
})) {
  test(`displays type ${type}`, () => {
    const needsReview = type === "UNKNOWN" || type === "MIXED";
    const view = classificationView({
      ...result, document_type: type,
      classification_status: needsReview ? "needs_review" : "classified",
      allow_extraction: !needsReview,
    });
    assert.equal(view.kind, "result");
    assert.equal(view.type, expected);
    assert.equal(view.allowExtraction, !needsReview);
    assert.equal(view.status, needsReview ? "Cần kiểm tra" : "Đã phân loại");
  });
}

test("distinguishes missing classification from UNKNOWN and 0% confidence", () => {
  assert.equal(classificationView(null).kind, "missing");
  const view = classificationView({
    ...result, document_type: "UNKNOWN", confidence: 0,
    classification_status: "needs_review", allow_extraction: false,
  });
  assert.equal(view.confidence, 0);
  assert.equal(view.confidenceText, "0%");
  assert.equal(view.kind, "result");
});

test("shows low confidence without changing backend status or extraction permission", () => {
  const view = classificationView({
    ...result, confidence: 0.3, classification_status: "needs_review",
    allow_extraction: false,
  });
  assert.equal(view.confidenceText, "30%");
  assert.equal(view.statusCode, "needs_review");
  assert.equal(view.allowExtraction, false);
  assert.equal(view.targetState, result.target_state);
  assert.equal(view.reason, result.reason);
});

test("rejects malformed responses rather than presenting invented values", () => {
  for (const patch of [
    { document_type: "unsupported" }, { document_type: "toString" },
    { classification_status: "approved" }, { confidence: 95 },
    { confidence: -0.1 }, { confidence: "0.95" }, { confidence: NaN },
    { reason: null }, { allow_extraction: "false" }, { target_state: null },
  ]) assert.equal(classificationView({ ...result, ...patch }).kind, "invalid");
  assert.equal(classificationView({}).kind, "invalid");
});

test("reads only explicit backend classification from the selected document", () => {
  const doc = { document_id: "a", classification: result };
  assert.equal(getClassification("a", doc, null), result);
  assert.equal(getClassification("a", null, { document_id: "a", classification: result }), result);
  assert.equal(getClassification("a", null, {
    document_id: "a", run: { metadata: { classification: result } },
  }), result);
  assert.equal(getClassification("b", doc, { document_id: "c", classification: result }), null);
  assert.equal(getClassification("a", { document_id: "a", file_name: "invoice.pdf" },
    { document_id: "a", run: { status: "succeeded", metadata: {} } }), null);
});

test("preserves explicit backend result even if there is no extraction run", () => {
  assert.equal(getClassification("a", null, {
    document_id: "a", classification: result, run: null,
  }), result);
});

for (const [type, expected] of Object.entries({
  tax_invoice: "Hóa đơn GTGT",
  sales_invoice: "Hóa đơn bán hàng",
  adjustment_invoice: "Hóa đơn điều chỉnh",
  replacement_invoice: "Hóa đơn thay thế",
  state_budget_payment: "Chứng từ nộp NSNN",
  tax_notice: "Thông báo thuế",
  fee_receipt: "Biên lai phí, lệ phí",
  pit_withholding: "Chứng từ khấu trừ thuế TNCN",
  unknown: "Không xác định",
})) {
  test(`reads real parser metadata for ${type} without inventing classifier fields`, () => {
    const value = getClassification("a", null, {
      document_id: "a",
      run: { status: "needs_review", metadata: { document_type: type } },
    });
    const view = classificationView(value);
    assert.deepEqual(view, { kind: "type_only", type: expected, typeCode: type });
  });
}

test("does not infer XML classification or use another document's metadata", () => {
  assert.equal(getClassification("a", null, { document_id: "a",
    run: { status: "succeeded", metadata: { schema_passed: true } } }), null);
  assert.equal(getClassification("a", null, { document_id: "b",
    run: { metadata: { document_type: "tax_invoice" } } }), null);
});

test("full explicit classifier result has priority over parser type metadata", () => {
  assert.equal(getClassification("a", null, { document_id: "a", classification: result,
    run: { metadata: { document_type: "tax_invoice" } } }), result);
});
