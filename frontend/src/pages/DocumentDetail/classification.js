// ClassificationResult from G4T-54/55, PR #40.
// Current pipeline exposes parser-detected document_type under run.metadata.
// Keep support for a full ClassificationResult where explicitly supplied.
const TYPE_LABELS = {
  INVOICE: "Hóa đơn",
  TAX_NOTICE: "Thông báo thuế",
  TAX_PAYMENT_RECEIPT: "Giấy nộp tiền / biên lai thuế",
  UNKNOWN: "Không xác định",
  MIXED: "Nhiều loại chứng từ",
  tax_invoice: "Hóa đơn GTGT",
  sales_invoice: "Hóa đơn bán hàng",
  adjustment_invoice: "Hóa đơn điều chỉnh",
  replacement_invoice: "Hóa đơn thay thế",
  state_budget_payment: "Chứng từ nộp NSNN",
  tax_notice: "Thông báo thuế",
  fee_receipt: "Biên lai phí, lệ phí",
  pit_withholding: "Chứng từ khấu trừ thuế TNCN",
  unknown: "Không xác định",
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
  const full = doc?.classification ?? result?.classification ??
    result?.run?.metadata?.classification;
  if (full != null) return full;
  const type = result?.run?.metadata?.document_type;
  if (typeof type === "string" && type.trim()) {
    return { document_type: type, metadataOnly: true };
  }
  return null;
}

export function classificationView(value) {
  if (value == null) return { kind: "missing" };
  if (typeof value !== "object" || Array.isArray(value)) {
    return { kind: "invalid" };
  }

  const type = labelFor(TYPE_LABELS, value.document_type);
  // Parser metadata describes only a type. Never invent confidence,
  // classifier status, reason or extraction permission from OCR status.
  if (value.metadataOnly === true) {
    return type ? { kind: "type_only", type, typeCode: value.document_type } :
      { kind: "invalid" };
  }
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
