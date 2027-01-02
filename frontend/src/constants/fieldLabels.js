
/**
 * G4T-113 - Sprint 6
 * Vietnamese display labels for extracted document fields.
 *
 * Presentation only:
 * Do not modify original field keys, values, API payloads
 * or database records.
 */

export const FIELD_LABELS = Object.freeze({
  // Invoice and document information
  invoice_form: "Ký hiệu mẫu số hóa đơn",
  invoice_series: "Ký hiệu hóa đơn",
  invoice_number: "Số hóa đơn",
  issue_date: "Ngày lập chứng từ",
  receipt_number: "Số biên lai / chứng từ",
  reference_code: "Mã tham chiếu",
  tax_authority_code: "Mã của cơ quan thuế",
  direction: "Chiều giao dịch",

  // Seller information
  seller_name: "Tên người bán",
  seller_tax_id: "Mã số thuế người bán",
  seller_address: "Địa chỉ người bán",

  // Buyer information
  buyer_name: "Tên người mua",
  buyer_tax_id: "Mã số thuế người mua",
  buyer_address: "Địa chỉ người mua",

  // Amounts and taxes
  currency: "Đơn vị tiền tệ",
  exchange_rate: "Tỷ giá",
  vat_rate: "Thuế suất GTGT",
  net_total: "Tổng tiền chưa thuế",
  tax_total: "Tổng tiền thuế",
  gross_total: "Tổng tiền thanh toán",
  gross_total_in_words: "Tổng tiền thanh toán bằng chữ",

  // Personal income tax
  taxable_income: "Thu nhập chịu thuế",
  tax_withheld: "Số thuế đã khấu trừ",
  income_period: "Kỳ thu nhập",

  // Related invoices
  related_invoice_nature: "Tính chất hóa đơn liên quan",
  related_invoice_form: "Ký hiệu mẫu số hóa đơn liên quan",
  related_invoice_series: "Ký hiệu hóa đơn liên quan",
  related_invoice_number: "Số hóa đơn liên quan",
  related_invoice_date: "Ngày lập hóa đơn liên quan",

  // Extended fields
  line_items: "Chi tiết hàng hóa, dịch vụ",
  page_text: "Nội dung văn bản của trang",
});

const TAX_BREAKDOWN_LABELS = Object.freeze({
  rate: "Thuế suất",
  net_amount: "Tiền chưa thuế",
  tax_amount: "Tiền thuế",
});

const TAX_BREAKDOWN_PATTERN =
  /^tax_breakdown\[(\d+)\]\.(\w+)$/;

/**
 * Resolve a field key to its Vietnamese display label.
 *
 * Unknown keys are returned unchanged.
 * Missing or invalid keys use a safe display fallback.
 *
 * @param {string} fieldKey
 * @returns {string}
 */
export function resolveFieldLabel(fieldKey) {
  if (
    typeof fieldKey !== "string" ||
    fieldKey.trim() === ""
  ) {
    return "Trường chưa xác định";
  }

  // Static field labels
  if (
    Object.prototype.hasOwnProperty.call(
      FIELD_LABELS,
      fieldKey
    )
  ) {
    return FIELD_LABELS[fieldKey];
  }

  // Dynamic XML tax breakdown fields
  const match = TAX_BREAKDOWN_PATTERN.exec(fieldKey);

  if (match) {
    const [, index, name] = match;

    if (
      Object.prototype.hasOwnProperty.call(
        TAX_BREAKDOWN_LABELS,
        name
      )
    ) {
      const group = Number(index);

      if (Number.isSafeInteger(group) && group >= 1) {
  return `${TAX_BREAKDOWN_LABELS[name]} – Nhóm ${group}`;
}
    }
  }

  return fieldKey;
}


export function resolveDocumentFieldLabel(fieldKey, documentType) {
  if (documentType === "pit_withholding") {
    const labels = {
      invoice_form: "Mẫu chứng từ", invoice_series: "Ký hiệu chứng từ", reference_code: "Số chứng từ / mã tham chiếu",
      seller_name: "Tên đơn vị chi trả", seller_tax_id: "Mã số thuế đơn vị chi trả", seller_address: "Địa chỉ đơn vị chi trả",
      buyer_name: "Tên người nhận thu nhập", buyer_tax_id: "Mã số thuế người nhận", buyer_address: "Địa chỉ người nhận",
    };
    if (Object.hasOwn(labels, fieldKey)) return labels[fieldKey];
  }
  return resolveFieldLabel(fieldKey);
}

export function isApplicableDocumentField(field) {
  return field?.source_anchor?.reason !== "not_applicable_for_document_type";
}
