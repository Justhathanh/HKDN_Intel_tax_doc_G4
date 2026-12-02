
import React from "react";
import { createBrowserRouter } from "react-router-dom";
import MainLayout from "../layouts/MainLayout";
import Dashboard from "../pages/Dashboard/Dashboard";

function TemporaryPage({ title, description }) {
  return (
    <section>
      <h1 className="page-title">{title}</h1>

      <p className="page-description">
        {description}
      </p>

      <div className="content-card">
        Giao diện đang được phát triển.
      </div>
    </section>
  );
}

const router = createBrowserRouter([
  {
    path: "/",
    element: <MainLayout />,
    children: [
      {
        index: true,
        element: <Dashboard />,
      },
      {
        path: "clients",
        element: (
          <TemporaryPage
            title="Khách hàng"
            description="Quản lý danh sách khách hàng Pilot."
          />
        ),
      },
      {
        path: "tax-batches",
        element: (
          <TemporaryPage
            title="Hồ sơ thuế"
            description="Quản lý hồ sơ theo khách hàng và kỳ thuế."
          />
        ),
      },
      {
        path: "upload",
        element: (
          <TemporaryPage
            title="Tiếp nhận chứng từ"
            description="Tải lên chứng từ và theo dõi quá trình tiếp nhận."
          />
        ),
      },
      {
        path: "documents",
        element: (
          <TemporaryPage
            title="Danh sách chứng từ"
            description="Tra cứu và quản lý chứng từ thuế."
          />
        ),
      },
      {
        path: "document-detail",
        element: (
          <TemporaryPage
            title="Chi tiết & OCR"
            description="Xem tài liệu gốc và kết quả trích xuất dữ liệu."
          />
        ),
      },
      {
        path: "processing-history",
        element: (
          <TemporaryPage
            title="Lịch sử xử lý"
            description="Theo dõi ProcessingJob, Retry và Dead Letter."
          />
        ),
      },
      {
        path: "audit-logs",
        element: (
          <TemporaryPage
            title="Audit & Security"
            description="Theo dõi nhật ký hoạt động và bảo mật hệ thống."
          />
        ),
      },
      {
        path: "*",
        element: (
          <TemporaryPage
            title="Không tìm thấy trang"
            description="Đường dẫn không tồn tại."
          />
        ),
      },
    ],
  },
]);

export default router;
