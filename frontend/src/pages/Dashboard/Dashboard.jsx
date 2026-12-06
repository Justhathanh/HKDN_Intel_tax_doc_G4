
import React from "react";
import { Link } from "react-router-dom";

const statistics = [
  { label: "Khách hàng", icon: "♙", color: "#2563eb" },
  { label: "Hồ sơ thuế", icon: "▤", color: "#0891b2" },
  { label: "Tổng chứng từ", icon: "▧", color: "#7c3aed" },
  { label: "Đang xử lý", icon: "◷", color: "#d97706" },
  { label: "Chờ kiểm duyệt", icon: "◎", color: "#ea580c" },
  { label: "Đã hoàn thành", icon: "✓", color: "#16a34a" },
];

export default function Dashboard() {
  return (
    <section>
      <h1 className="page-title">Dashboard</h1>

      <p className="page-description">
        Tổng quan hoạt động tiếp nhận và xử lý chứng từ thuế.
      </p>

      <div className="stats-grid">
        {statistics.map((item) => (
          <div className="stat-card" key={item.label}>
            <div
              className="stat-icon"
              style={{ color: item.color }}
            >
              {item.icon}
            </div>

            <div className="stat-label">{item.label}</div>
            <div className="stat-value">—</div>
            <div className="stat-note">
              Chờ dữ liệu Backend
            </div>
          </div>
        ))}
      </div>

      <div className="dashboard-grid">
        <div className="content-card">
          <h2>Khách hàng Pilot</h2>
          <p className="stat-note">
            Danh sách khách hàng được cấp quyền quản lý.
          </p>

          <div className="dashboard-empty">
            Chờ kết nối danh sách khách hàng Pilot.
          </div>

          <Link className="dashboard-button" to="/clients">
            Xem danh sách khách hàng
          </Link>
        </div>

        <div className="content-card">
          <h2>Hiệu suất xử lý</h2>

          <div className="metric-row">
            <span>Tỷ lệ xử lý thành công</span>
            <strong>—</strong>
          </div>

          <div className="metric-track" />

          <div className="metric-row">
            <span>Tỷ lệ xử lý lỗi</span>
            <strong>—</strong>
          </div>

          <div className="metric-track" />

          <Link
            className="dashboard-button"
            to="/processing-history"
          >
            Xem lịch sử xử lý
          </Link>
        </div>
      </div>

      <div className="content-card">
        <h2>Hoạt động gần đây</h2>

        <div className="dashboard-table-wrapper">
          <table className="dashboard-table">
            <thead>
              <tr>
                <th>Chứng từ</th>
                <th>Khách hàng</th>
                <th>Trạng thái</th>
                <th>Thời gian</th>
              </tr>
            </thead>

            <tbody>
              <tr>
                <td colSpan="4" className="dashboard-empty">
                  Chưa có dữ liệu hoạt động từ Backend.
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
