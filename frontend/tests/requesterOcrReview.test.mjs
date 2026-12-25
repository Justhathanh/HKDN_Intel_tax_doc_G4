import test from "node:test";
import assert from "node:assert/strict";
import { fieldConfidence, fieldReview, validateFieldNotes, inspectionSelection } from "../src/pages/Upload/requesterOcrReview.js";

const field = { id: "f1", field_name: "gross_total", field_status: "present",
  raw_value: "11.000.000", normalized_value: "11000000", effective_value: "11000000",
  corrected_value: null, confidence: 0.42 };
const violation = { id: "v1", scope: "field", extracted_field_id: "f1",
  rule_code: "confidence_threshold", status: "warning", message: "Độ tin cậy dưới ngưỡng" };

test("formats valid server confidence, preserves zero, and rejects absent/malformed confidence", () => {
  assert.equal(fieldConfidence(0), "0.0%");
  assert.equal(fieldConfidence(1), "100.0%");
  assert.equal(fieldConfidence(0.912), "91.2%");
  for (const bad of [null, undefined, NaN, Infinity, -0.1, 1.1, "0.8"]) {
    assert.equal(fieldConfidence(bad), "Chưa có");
  }
});
test("flags only server confidence violations for the exact field, not an invented threshold", () => {
  assert.equal(fieldReview(field).lowConfidence, false);
  assert.equal(fieldReview(field, [violation]).lowConfidence, true);
  assert.equal(fieldReview({ ...field, id: "f2" }, [violation]).lowConfidence, false);
  assert.equal(fieldReview(field, [{ ...violation, scope: "whole_document" }]).lowConfidence, false);
  assert.equal(fieldReview(field, [{ ...violation, status: "passed" }]).lowConfidence, false);
});
test("missing, failed and zero value remain distinct", () => {
  assert.equal(fieldReview({ ...field, field_status: "missing" }).missing, true);
  assert.equal(fieldReview({ ...field, raw_value: null, normalized_value: "", effective_value: null }).missing, true);
  assert.equal(fieldReview({ ...field, raw_value: "0", normalized_value: "0", effective_value: "0" }).missing, false);
  assert.equal(fieldReview(field, [{ ...violation, status: "failed" }]).failed, true);
});
test("groups validation by exact field ID and does not modify source", () => {
  const snapshot = structuredClone(field);
  const other = { ...violation, id: "v2", extracted_field_id: "other" };
  const passed = { ...violation, id: "v3", status: "passed" };
  assert.deepEqual(fieldReview(field, [violation, other, passed]).issues, [violation]);
  assert.deepEqual(field, snapshot);
});
test("uses exact backend field_name, produces unique trimmed field notes", () => {
  const fields = [field, { ...field, id: "f2" }, { id: "f3", field_name: "page_text" }];
  const drafts = { gross_total: "  Sai tổng tiền  " };
  assert.deepEqual(validateFieldNotes(drafts, fields), {
    valid: true, items: [{ field_name: "gross_total", reason: "Sai tổng tiền" }], message: "",
  });
  assert.equal(drafts.gross_total, "  Sai tổng tiền  ");
});
test("does not submit empty notes, unknown fields, raw page_text or oversized notes", () => {
  const fields = [field, { field_name: "page_text" }];
  for (const drafts of [{}, { gross_total: " " }, { page_text: "Sai" }, { other: "Sai" },
    { gross_total: "a".repeat(501) }]) {
    assert.equal(validateFieldNotes(drafts, fields).valid, false);
  }
  const many = Object.fromEntries(Array.from({ length: 101 }, (_, n) => ["field" + n, "Lý do"]));
  assert.equal(validateFieldNotes(many, Object.keys(many).map(field_name => ({ field_name }))).valid, false);
});
test("new inspection selects pending but explicit history link opens saved decision", () => {
  const rows = [
    { submission_id: "s1", document_id: "d1", outcome: "accepted" },
    { submission_id: "s2", document_id: "d2", outcome: "accepted" },
  ];
  const states = { d1: { triage_decision: "INVALID" }, d2: {} };
  assert.equal(inspectionSelection(rows, states), "s2");
  assert.equal(inspectionSelection(rows, states, "", "s1"), "s1");
  assert.equal(inspectionSelection(rows, states, "", "", "d1"), "s1");
  assert.equal(inspectionSelection(rows, states, "s1"), "s1");
});
test("after saving all rows or reopening history, a persisted decision stays visible", () => {
  const rows = [{ submission_id: "s1", document_id: "d1", outcome: "accepted" }];
  assert.equal(inspectionSelection(rows, { d1: { triage_decision: "INVALID" } }), "s1");
  assert.equal(inspectionSelection([], {}), "");
});
