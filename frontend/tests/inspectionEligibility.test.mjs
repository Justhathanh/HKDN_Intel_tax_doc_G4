import test from "node:test";
import assert from "node:assert/strict";
import { canSelectInspection, canAcceptInspection, shouldPollInspection } from
  "../src/pages/Upload/inspectionEligibility.js";

const item = { document_id: "a", outcome: "accepted", uploaded_by: "requester" };
const xmlField = { field_name: "invoice_number", extraction_method: "xml" };
const pdfField = { field_name: "invoice_number", extraction_method: "pdf_text" };
const ready = { document_id: "a", status: "received", extraction_status: "succeeded",
  document_type: null, fields: [xmlField], blocking: [], warnings: [] };
const selectable = (state, changes = {}, user = "requester", scope = true) =>
  canSelectInspection({ ...item, ...changes }, state, user, scope);

test("XML schema extraction is selectable even though Backend does not set document_type", () => {
  assert.equal(selectable(ready), true);
  assert.equal(canAcceptInspection(ready), true);
});
test("known PDF/OCR type plus structured fields is selectable", () => {
  assert.equal(selectable({ ...ready, document_type: "tax_invoice", fields: [pdfField] }), true);
});
test("missing PDF type or explicit unknown is never treated as classified", () => {
  assert.equal(selectable({ ...ready, fields: [pdfField] }), false);
  assert.equal(selectable({ ...ready, document_type: "unknown" }), false);
  assert.equal(selectable({ ...ready, document_type: "UNKNOWN" }), false);
});
test("pending and raw-text-only extraction stay disabled", () => {
  assert.equal(selectable({ ...ready, extraction_status: "running" }), false);
  assert.equal(selectable({ ...ready, fields: [{ field_name: "page_text", extraction_method: "ocr" }] }), false);
});
test("rejects duplicate receipt, other uploader, wrong document and absent scope", () => {
  assert.equal(selectable(ready, { outcome: "duplicate" }), false);
  assert.equal(selectable(ready, {}, "different"), false);
  assert.equal(selectable({ ...ready, document_id: "b" }), false);
  assert.equal(selectable(ready, {}, "requester", false), false);
});
test("keeps decided, locked, quarantined or inaccessible documents disabled", () => {
  for (const changes of [
    { triage_decision: "ACCEPT" }, { review_status: "APPROVED" },
    { status: "quarantined" }, { unavailable: "403" },
  ]) assert.equal(selectable({ ...ready, ...changes }), false);
});
test("needs_review can be inspected but not ACCEPTed; validation blocks ACCEPT", () => {
  const needsReview = { ...ready, extraction_status: "needs_review" };
  assert.equal(selectable(needsReview), true);
  assert.equal(canAcceptInspection(needsReview), false);
  assert.equal(canAcceptInspection({ ...ready, blocking: ["mandatory"] }), false);
  assert.equal(canAcceptInspection({ ...ready, warnings: ["uncertain"] }), false);
  assert.equal(canAcceptInspection({ ...ready, warnings: undefined }), false);
});
test("only pending owned uploads poll; no polling after terminal result or access denial", () => {
  assert.equal(shouldPollInspection(item, null, "requester"), true);
  assert.equal(shouldPollInspection(item, { ...ready, extraction_status: null }, "requester"), true);
  assert.equal(shouldPollInspection(item, ready, "requester"), false);
  assert.equal(shouldPollInspection(item, { ...ready, extraction_status: "needs_review" }, "requester"), false);
  assert.equal(shouldPollInspection(item, { unavailableStatus: 404 }, "requester"), false);
  assert.equal(shouldPollInspection(item, { unavailableStatus: 0 }, "requester"), true);
  assert.equal(shouldPollInspection(item, null, "different"), false);
});
