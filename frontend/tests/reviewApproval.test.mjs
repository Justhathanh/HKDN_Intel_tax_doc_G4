import test from "node:test";
import assert from "node:assert/strict";
import { buildApproval, canApprove, describeExcluded } from "../src/pages/Approval/approvalRequest.js";
import { roleMenus } from "../src/auth/permissions.js";
import { changeLabel, collisionText, documentTypeLabel, isAdminIntervention, isNote, reasonLabel, reviewStatusLabel,
  withCurrent }
  from "../src/pages/Review/workflowLabels.js";

const ready = { document_id: "a", file_name: "a.xml", eligible: true, needs_override: false, data_version: "v-a" };
const twin = { document_id: "b", file_name: "b.xml", eligible: false, needs_override: true, data_version: "v-b" };
const blocked = { document_id: "c", file_name: "c.xml", eligible: false, needs_override: false, data_version: "v-c" };
const pending = [ready, twin, blocked];

test("chỉ gửi hồ sơ được chọn, đủ điều kiện, kèm phiên bản đang xem", () => {
  assert.deepEqual(buildApproval(pending, ["a", "b", "c"], {}, "  ok "), {
    document_ids: ["a"], note: "ok", expected_versions: { a: "v-a" }, identity_overrides: [],
  });
  assert.deepEqual(buildApproval(pending, [], { b: "x" }).document_ids, []);
});

test("trùng định danh chỉ duyệt được khi có lý do", () => {
  assert.equal(canApprove(twin, { b: "   " }), false);
  assert.equal(canApprove(blocked, { c: "lý do" }), false);
  assert.deepEqual(buildApproval(pending, ["b"], { b: " Bản phát hành lại " }), {
    document_ids: ["b"], note: null, expected_versions: { b: "v-b" },
    identity_overrides: [{ document_id: "b", reason: "Bản phát hành lại" }],
  });
});

test("lý do không duyệt hiện tên file và nhãn tiếng Việt", () => {
  assert.deepEqual(describeExcluded([{ document_id: "b", reason: "identity_collision" }], pending),
    [`b.xml: ${reasonLabel("identity_collision")}`]);
  assert.deepEqual(describeExcluded(undefined, pending), []);
});

test("mã lạ vẫn hiển thị an toàn", () => {
  assert.equal(reasonLabel("ma_moi"), "ma_moi");
  assert.equal(reviewStatusLabel("constructor"), "constructor");
  assert.equal(documentTypeLabel("loai_moi"), "loai_moi");
  assert.equal(documentTypeLabel("tax_invoice"), "Hóa đơn GTGT");
});

test("lịch sử phân biệt ghi chú và lần sửa trường", () => {
  assert.equal(isNote({ field_name: "__manager_note__" }), true);
  assert.equal(isNote({ field_name: "buyer_name" }), false);
  assert.equal(changeLabel({ field_name: "buyer_name" }), "buyer_name");
});

test("chứng từ trùng ngoài phạm vi không lộ thông tin", () => {
  assert.match(collisionText({ document_id: null }), /ngoài phạm vi/);
  assert.match(collisionText({ document_id: "x", file_name: "x.xml", review_status: "APPROVED", same_amount: false }),
    /x\.xml · Đã duyệt · khác tổng tiền/);
});

test("bộ lọc giữ giá trị đang chọn khi queue mới không có", () => {
  assert.deepEqual(withCurrent(["b"], "a"), ["a", "b"]);
  assert.deepEqual(withCurrent(["a"], ""), ["a"]);
});

test("Admin không có màn Reviewer, Manager hay chứng từ", () => {
  for (const page of ["review", "approval", "documents", "upload", "exports", "jobs"]) {
    assert.equal(roleMenus.administrator.includes(page), false, page);
  }
});

test("chỉ tài khoản Quản trị viên phải ghi lý do can thiệp", () => {
  assert.equal(isAdminIntervention({ system_roles: ["administrator"], engagements: [] }), true);
  assert.equal(isAdminIntervention({ system_roles: [], engagements: [{ roles: ["engagement_manager"] }] }), false);
  assert.equal(isAdminIntervention(undefined), false);
});
