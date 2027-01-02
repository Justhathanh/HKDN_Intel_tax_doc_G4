
import test from "node:test";
import assert from "node:assert/strict";

import {
  FIELD_LABELS,
  resolveFieldLabel,
} from "../src/constants/fieldLabels.js";

const EXPECTED_LABELS = {
  invoice_form: "Ký hiệu mẫu số hóa đơn",
  invoice_series: "Ký hiệu hóa đơn",
  invoice_number: "Số hóa đơn",
  issue_date: "Ngày lập chứng từ",
  receipt_number: "Số biên lai / chứng từ",
  reference_code: "Mã tham chiếu",
  tax_authority_code: "Mã của cơ quan thuế",
  direction: "Chiều giao dịch",
  seller_name: "Tên người bán",
  seller_tax_id: "Mã số thuế người bán",
  seller_address: "Địa chỉ người bán",
  buyer_name: "Tên người mua",
  buyer_tax_id: "Mã số thuế người mua",
  buyer_address: "Địa chỉ người mua",
  currency: "Đơn vị tiền tệ",
  exchange_rate: "Tỷ giá",
  vat_rate: "Thuế suất GTGT",
  net_total: "Tổng tiền chưa thuế",
  tax_total: "Tổng tiền thuế",
  gross_total: "Tổng tiền thanh toán",
  gross_total_in_words: "Tổng tiền thanh toán bằng chữ",
  taxable_income: "Thu nhập chịu thuế",
  tax_withheld: "Số thuế đã khấu trừ",
  income_period: "Kỳ thu nhập",
  related_invoice_nature: "Tính chất hóa đơn liên quan",
  related_invoice_form: "Ký hiệu mẫu số hóa đơn liên quan",
  related_invoice_series: "Ký hiệu hóa đơn liên quan",
  related_invoice_number: "Số hóa đơn liên quan",
  related_invoice_date: "Ngày lập hóa đơn liên quan",
  line_items: "Chi tiết hàng hóa, dịch vụ",
  page_text: "Nội dung văn bản của trang",
};

// 1. Static field coverage
test("maps all 31 known extracted field keys", () => {
  assert.deepEqual(FIELD_LABELS, EXPECTED_LABELS);

  for (const [key, expected] of Object.entries(EXPECTED_LABELS)) {
    assert.equal(resolveFieldLabel(key), expected);
  }
});

// 2. Dynamic XML tax breakdown
test("maps XML tax breakdown using one-based indexes", () => {
  assert.equal(
    resolveFieldLabel("tax_breakdown[1].rate"),
    "Thuế suất – Nhóm 1"
  );

  assert.equal(
    resolveFieldLabel("tax_breakdown[2].net_amount"),
    "Tiền chưa thuế – Nhóm 2"
  );

  assert.equal(
    resolveFieldLabel("tax_breakdown[3].tax_amount"),
    "Tiền thuế – Nhóm 3"
  );

  assert.equal(
    resolveFieldLabel("tax_breakdown[10].rate"),
    "Thuế suất – Nhóm 10"
  );
});

// 3. Unknown field fallback
test("preserves unknown field keys", () => {
  const keys = [
    "unknown_field",
    "custom_extension",
    "future_invoice_field",
    "tax_breakdown[1].unknown",
  ];

  for (const key of keys) {
    assert.equal(resolveFieldLabel(key), key);
  }
});

// 4. Invalid XML indexes
test("preserves invalid tax breakdown keys", () => {
  const keys = [
    "tax_breakdown[0].rate",
    "tax_breakdown[-1].rate",
    "tax_breakdown[abc].rate",
    "tax_breakdown[1.5].rate",
    "tax_breakdown[9007199254740992].rate",
  ];

  for (const key of keys) {
    assert.equal(resolveFieldLabel(key), key);
  }
});

// 5. Missing and invalid input
test("handles missing or invalid field keys safely", () => {
  const inputs = [
    null,
    undefined,
    "",
    "   ",
    123,
    {},
    [],
    true,
  ];

  for (const input of inputs) {
    assert.equal(
      resolveFieldLabel(input),
      "Trường chưa xác định"
    );
  }
});

// 6. Prototype properties
test("does not resolve inherited object properties", () => {
  const keys = [
    "constructor",
    "__proto__",
    "toString",
    "hasOwnProperty",
    "tax_breakdown[1].constructor",
  ];

  for (const key of keys) {
    assert.equal(resolveFieldLabel(key), key);
  }
});

// 7. Preserve original extracted data
test("display mapping does not mutate original extracted data", () => {
  const field = {
    id: "field-001",
    field_name: "seller_tax_id",
    raw_value: "0312345678",
    normalized_value: "0312345678",
    effective_value: "0312345678",
    confidence: 0.98,
    field_status: "valid",
  };

  const original = structuredClone(field);

  const displayLabel = resolveFieldLabel(field.field_name);

  assert.equal(displayLabel, "Mã số thuế người bán");
  assert.deepEqual(field, original);
  assert.equal(field.field_name, "seller_tax_id");
  assert.equal(field.raw_value, "0312345678");
});

// 8. Preserve original API payload
test("display mapping keeps original field issue payload", () => {
  const fieldIssues = {
    seller_tax_id: "Mã số thuế không hợp lệ",
  };

  const original = structuredClone(fieldIssues);

  const displayLabels = Object.keys(fieldIssues).map(
    resolveFieldLabel
  );

  assert.deepEqual(displayLabels, [
    "Mã số thuế người bán",
  ]);

  const payload = Object.entries(fieldIssues).map(
    ([field_name, reason]) => ({
      field_name,
      reason,
    })
  );

  assert.deepEqual(payload, [
    {
      field_name: "seller_tax_id",
      reason: "Mã số thuế không hợp lệ",
    },
  ]);

  assert.deepEqual(fieldIssues, original);
});

// 9. Mapping immutability
test("field label constants cannot be modified", () => {
  assert.equal(Object.isFrozen(FIELD_LABELS), true);

  assert.throws(() => {
    FIELD_LABELS.seller_tax_id = "Modified label";
  }, TypeError);

  assert.equal(
    FIELD_LABELS.seller_tax_id,
    "Mã số thuế người bán"
  );
});
