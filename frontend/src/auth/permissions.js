export const roleLabels = {
  administrator: "Quản trị viên",
  requester: "Nhân viên gửi chứng từ",
  reviewer: "Nhân viên kiểm duyệt",
  engagement_manager: "Quản lý dịch vụ",
};

export const roleMenus = {
  administrator: ["clients", "upload", "documents", "jobs", "review", "approval", "exports", "engagements", "permissions", "tax-intelligence", "trash"],
  requester: ["clients", "upload", "documents", "jobs", "exports", "tax-intelligence", "trash"],
  reviewer: ["clients", "documents", "review", "jobs", "tax-intelligence", "trash"],
  engagement_manager: ["clients", "documents", "jobs", "engagements", "approval", "exports", "tax-intelligence", "trash"],
};

export const pages = {
  clients: "Khách hàng",
  upload: "Tiếp nhận chứng từ",
  documents: "Danh sách chứng từ",
  jobs: "Lịch sử xử lý",
  review: "Kiểm duyệt & OCR",
  approval: "Phê duyệt chứng từ",
  exports: "Xuất dữ liệu",
  engagements: "Engagement",
  permissions: "Tài khoản & phân quyền",
  "tax-intelligence": "Đối soát & bằng chứng",
  trash: "Thùng rác",
};
