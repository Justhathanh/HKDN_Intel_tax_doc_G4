
import React, { useState } from "react";
import { pilotCompanies } from "../../data/pilotCompanies";

export default function Clients() {
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState(null);

  const keyword = search.trim().toLowerCase();

  const companies = pilotCompanies.filter((company) =>
    `${company.name} ${company.legalName} ${company.taxId} ${company.industry}`
      .toLowerCase()
      .includes(keyword)
  );

  return (
    <section>
      <h1 className="page-title">Quản lý khách hàng</h1>

      <p className="page-description">
        Danh sách công ty mẫu từ THTAX Dataset Studio.
      </p>

      <div className="client-stats">
        <div className="client-stat">
          <span>Tổng khách hàng mẫu</span>
          <strong>{pilotCompanies.length}</strong>
        </div>

        <div className="client-stat">
          <span>Đang hoạt động</span>
          <strong>
            {pilotCompanies.filter(c => c.status === "active").length}
          </strong>
        </div>

        <div className="client-stat">
          <span>Lưu trữ</span>
          <strong>
            {pilotCompanies.filter(c => c.status !== "active").length}
          </strong>
        </div>
      </div>

      <div className="content-card">
        <div className="client-toolbar">
          <h2>Danh sách khách hàng</h2>

          <input
            className="client-search"
            placeholder="Tìm tên công ty, mã số thuế..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <div className="client-table-wrapper">
          <table className="client-table">
            <thead>
              <tr>
                <th>STT</th>
                <th>Khách hàng</th>
                <th>Mã số thuế</th>
                <th>Lĩnh vực</th>
                <th>Trạng thái mẫu</th>
                <th>Thao tác</th>
              </tr>
            </thead>

            <tbody>
              {companies.map((company, index) => (
                <tr key={company.taxId}>
                  <td>{index + 1}</td>
                  <td>
                    <strong>{company.name}</strong>
                    <small>{company.legalName}</small>
                  </td>
                  <td>{company.taxId}</td>
                  <td>{company.industry}</td>
                  <td>
                    <span className="client-status">
                      Đang hoạt động
                    </span>
                  </td>
                  <td>
                    <button
                      className="client-button"
                      onClick={() => setSelected(company)}
                    >
                      Chi tiết
                    </button>
                  </td>
                </tr>
              ))}

              {companies.length === 0 && (
                <tr>
                  <td colSpan={6}>
                    Không tìm thấy khách hàng phù hợp.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {selected && (
        <div className="content-card">
          <h2>Thông tin khách hàng</h2>
          <p><strong>Tên:</strong> {selected.legalName}</p>
          <p><strong>Mã số thuế:</strong> {selected.taxId}</p>
          <p><strong>Lĩnh vực:</strong> {selected.industry}</p>
          <p><strong>Nguồn:</strong> THTAX Dataset Studio</p>
          <p>Dữ liệu giả lập, chưa đồng bộ Backend.</p>

          <button
            className="client-button"
            onClick={() => setSelected(null)}
          >
            Đóng
          </button>
        </div>
      )}
    </section>
  );
}
