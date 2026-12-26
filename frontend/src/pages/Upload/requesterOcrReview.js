// Display only data supplied by the review API; do not infer classifier scores
// or impose a new OCR confidence threshold on the client.
const issueStatuses = new Set(["failed", "warning", "not_checked", "skipped"]);
const absent = (value) => value == null || (typeof value === "string" && !value.trim());

export function fieldConfidence(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1
    ? (value * 100).toFixed(1) + "%" : "Chưa có";
}

export function fieldReview(field, validations = []) {
  const issues = validations.filter((item) => item.scope === "field" &&
    item.extracted_field_id === field.id && issueStatuses.has(item.status));
  const missing = field.field_status === "missing" ||
    [field.raw_value, field.normalized_value, field.corrected_value, field.effective_value].every(absent);
  const lowConfidence = field.field_status === "low_confidence" ||
    issues.some((item) => item.rule_code === "confidence_threshold" &&
      ["failed", "warning"].includes(item.status));
  const failed = issues.some((item) => item.status === "failed") ||
    ["invalid", "failed"].includes(field.field_status);
  return { issues, missing, lowConfidence, failed, confidence: fieldConfidence(field.confidence) };
}

// The triage API identifies issues by field_name, not field ID. Repeated
// field names share one note and page_text is never an editable field.
export function validateFieldNotes(notes, fields = []) {
  const names = new Set(fields.filter((field) => field.field_name !== "page_text")
    .map((field) => field.field_name));
  const entries = Object.entries(notes || {});
  if (!entries.length) return { valid: false, items: [], message: "Chọn ít nhất một trường cần ghi chú." };
  if (entries.length > 100) return { valid: false, items: [], message: "Tối đa 100 trường mỗi quyết định." };
  const items = entries.map(([field_name, reason]) => ({ field_name, reason: reason.trim() }));
  if (items.some(({ field_name, reason }) => !names.has(field_name) ||
      !field_name.trim() || field_name.length > 128 || !reason || reason.length > 500)) {
    return { valid: false, items: [], message: "Mỗi trường phải có lý do hợp lệ (tối đa 500 ký tự)." };
  }
  return { valid: true, items, message: "" };
}

// Keep the accepted receipt selected on refresh even after triage. A fresh
// upload still defaults to pending work; a direct link reopens its receipt.
export function inspectionSelection(rows, states, current, initialSubmissionId, initialDocumentId) {
  return (rows.find((item) => item.submission_id === current) ||
    rows.find((item) => initialSubmissionId && item.submission_id === initialSubmissionId) ||
    rows.find((item) => initialDocumentId && item.document_id === initialDocumentId && item.outcome === "accepted") ||
    rows.find((item) => !item.document_id || !states[item.document_id]?.triage_decision) ||
    rows[0])?.submission_id || "";
}
