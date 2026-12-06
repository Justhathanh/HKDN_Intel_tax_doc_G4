
import React from "react";
import { NavLink } from "react-router-dom";

const menus = [
  { path: "/", label: "Dashboard", icon: "▦" },
  { path: "/clients", label: "Khách hàng", icon: "♙" },
  { path: "/tax-batches", label: "Hồ sơ thuế", icon: "▤" },
  { path: "/upload", label: "Tiếp nhận chứng từ", icon: "↑" },
  { path: "/documents", label: "Danh sách chứng từ", icon: "▧" },
  { path: "/document-detail", label: "Chi tiết & OCR", icon: "◎" },
  { path: "/processing-history", label: "Lịch sử xử lý", icon: "◷" },
  { path: "/audit-logs", label: "Audit & Security", icon: "◇" },
];

export default function Sidebar() {
  return (
    <aside className="sidebar">
      <div className="sidebar-brand">
        <div className="brand-logo">TH</div>
        <div>
          <h2>THTAX</h2>
          <span>Tax Management System</span>
        </div>
      </div>

      <div className="sidebar-label">
        QUẢN LÝ NGHIỆP VỤ
      </div>

      <nav className="sidebar-nav">
        {menus.map((menu) => (
          <NavLink
            key={menu.path}
            to={menu.path}
            end={menu.path === "/"}
            className={({ isActive }) =>
              `sidebar-link ${isActive ? "active" : ""}`
            }
          >
            <span className="menu-icon">{menu.icon}</span>
            <span>{menu.label}</span>
          </NavLink>
        ))}
      </nav>

      <div className="sidebar-footer">
        <strong>THTAX Platform</strong>
        <span>Pilot Environment</span>
      </div>
    </aside>
  );
}
