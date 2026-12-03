
import React from "react";

export default function Header() {
  return (
    <header className="main-header">
      <div className="header-title">
        Hệ thống quản lý chứng từ thuế
      </div>

      <div className="header-user">
        <span className="environment-badge">
          PILOT
        </span>

        <div className="user-avatar">NV</div>

        <div className="user-info">
          <strong>Nhân viên</strong>
          <span>Môi trường phát triển</span>
        </div>
      </div>
    </header>
  );
}
