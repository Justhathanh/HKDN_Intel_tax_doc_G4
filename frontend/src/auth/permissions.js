export const roleLabels = {
  administrator: "Quản trị viên",
  requester: "Nhân viên gửi chứng từ",
  reviewer: "Nhân viên kiểm duyệt",
  engagement_manager: "Quản lý dịch vụ",
};

export const roleMenus = {
  administrator: ["clients", "engagements", "permissions"],
  requester: ["clients", "upload", "documents", "jobs"],
  reviewer: ["clients", "documents", "review", "jobs"],
  engagement_manager: ["clients", "upload", "documents", "jobs", "engagements", "approval"],
};

export const pages = {
  clients: "Khách hàng",
  upload: "Tiếp nhận chứng từ",
  documents: "Danh sách chứng từ",
  jobs: "Lịch sử xử lý",
  review: "Kiểm duyệt & OCR",
  approval: "Phê duyệt chứng từ",
  engagements: "Engagement",
  permissions: "Phân quyền",
};
