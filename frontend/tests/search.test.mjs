import test from "node:test";
import assert from "node:assert/strict";
import { matchesSearch, normalizeSearch } from "../src/components/search.js";

test("Vietnamese search handles accents, case and đ", () => {
  assert.equal(normalizeSearch("  ĐỒNG THÁP  "), "dong thap");
  assert.ok(matchesSearch("cong ty thang long", "CÔNG TY THĂNG LONG"));
});
test("multiple search words may match separate fields", () => {
  assert.ok(matchesSearch("0912 demo", "09123456", "demo.requester1"));
  assert.equal(matchesSearch("0912 absent", "09123456", "demo.requester1"), false);
});
test("blank query matches all authorized loaded records", () => {
  assert.ok(matchesSearch("    ", null, undefined));
});
test("finds filenames and exact identifier fragments", () => {
  assert.ok(matchesSearch("vat10.xml", "tct_hdon_01_vat10.xml", "batch-123"));
  assert.ok(matchesSearch("batch-123", "tct_hdon_01_vat10.xml", "batch-123"));
});
test("missing fields are safe and numeric values searchable", () => {
  assert.equal(matchesSearch("null", null, undefined), false);
  assert.ok(matchesSearch("0", 0));
});
test("filter preserves original data and input order", () => {
  const rows = Object.freeze([Object.freeze({name:"Hóa đơn A"}), Object.freeze({name:"Phiếu B"}), Object.freeze({name:"Hóa đơn C"})]);
  assert.deepEqual(rows.filter(row => matchesSearch("hoa don", row.name)).map(row => row.name), ["Hóa đơn A","Hóa đơn C"]);
  assert.equal(rows.length, 3);
});
