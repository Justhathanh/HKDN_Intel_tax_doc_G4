// ClassificationResult from G4T-54/55, PR #40.
// Backend transport is pending agreement: a nullable classification object on
// document or extraction detail, or the same object under run.metadata.
const TYPE_LABELS = {
  INVOICE: "Hóa đơn",
  TAX_NOTICE: "Thông báo thuế",
  TAX_PAYMENT_RECEIPT: "Giấy nộp tiền / biên lai thuế",
  UNKNOWN: "Không xác định",
  MIXED: "Nhiều loại chứng từ",
};

const STATUS_LABELS = {
  classified: "Đã phân loại",
  needs_review: "Cần kiểm tra",
};

const labelFor = (labels, value) =>
  typeof value === "string" && Object.hasOwn(labels, value)
    ? labels[value]
    : null;

export function getClassification(documentId, document, extraction) {
  if (!documentId) return null;
  const doc = document?.document_id === documentId ? document : null;
  const result = extraction?.document_id === documentId ? extraction : null;
  // Prefer the latest document-level classification, if the API exposes it.
  return doc?.classification ?? result?.classification ??
    result?.run?.metadata?.classification ?? null;
}

export function classificationView(value) {
  if (value == null) return { kind: "missing" };
  if (typeof value !== "object" || Array.isArray(value)) {
    return { kind: "invalid" };
  }

  const type = labelFor(TYPE_LABELS, value.document_type);
  const status = labelFor(STATUS_LABELS, value.classification_status);
  const validConfidence = typeof value.confidence === "number" &&
    Number.isFinite(value.confidence) &&
    value.confidence >= 0 && value.confidence <= 1;

  if (!type || !status || !validConfidence ||
      typeof value.reason !== "string" ||
      typeof value.target_state !== "string" || !value.target_state.trim() ||
      typeof value.allow_extraction !== "boolean") {
    return { kind: "invalid" };
  }

  return {
    kind: "result",
    type,
    typeCode: value.document_type,
    status,
    statusCode: value.classification_status,
    confidence: value.confidence,
    confidenceText: new Intl.NumberFormat("vi-VN", {
      style: "percent", maximumFractionDigits: 1,
    }).format(value.confidence),
    reason: value.reason,
    targetState: value.target_state,
    allowExtraction: value.allow_extraction,
  };
}
