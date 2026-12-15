import React, { useEffect, useMemo, useState } from "react";
import { listClients } from "../../services/clientService";

export default function Clients() {
  const [clients, setClients] = useState([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    listClients()
      .then((data) => { if (active) setClients(Array.isArray(data) ? data : []); })
      .catch((err) => { if (active) setError(err.message || "Không tải được khách hàng."); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  const filtered = useMemo(() => {
    const keyword = search.trim().toLocaleLowerCase("vi");
    if (!keyword) return clients;
    return clients.filter((client) =>
      `${client.name} ${client.tax_id} ${client.id}`.toLocaleLowerCase("vi").includes(keyword)
    );
  }, [clients, search]);

  return (
    <section>
      <div className="enterprise-heading">
        <div>
          <div className="eyebrow">THTAX WORKSPACE</div>
          <h1>Quản lý khách hàng</h1>
          <p className="muted">Danh sách khách hàng trong phạm vi tài khoản được cấp quyền.</p>
        </div>
      </div>

      <div className="client-stats">
        <div className="client-stat">
          <span>Tổng khách hàng được phép truy cập</span>
          <strong>{loading ? "—" : clients.length}</strong>
        </div>
        <div className="client-stat">
          <span>Engagement được phân công</span>
          <strong>{loading ? "—" : clients.reduce((sum, item) => sum + (item.engagements?.length || 0), 0)}</strong>
        </div>
        <div className="client-stat">
          <span>Nguồn dữ liệu</span>
          <strong style={{ fontSize: 18 }}>Backend</strong>
        </div>
      </div>

      <div className="panel">
        <div className="client-toolbar">
          <h2>Danh sách khách hàng</h2>
          <input
            className="client-search"
            placeholder="Tìm tên công ty, mã số thuế..."
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>

        {loading && <p className="empty">Đang tải dữ liệu từ Backend...</p>}
        {error && <div className="notice" role="alert">{error}</div>}
        {!loading && !error && (
          <div className="client-table-wrapper">
            <table className="client-table">
              <thead>
                <tr>
                  <th>STT</th>
                  <th>Khách hàng</th>
                  <th>Mã số thuế</th>
                  <th>Engagement</th>
                  <th>Vai trò được cấp</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((client, index) => (
                  <tr key={client.id}>
                    <td>{index + 1}</td>
                    <td><strong>{client.name}</strong></td>
                    <td>{client.tax_id}</td>
                    <td>
                      {client.engagements?.length
                        ? client.engagements.map((item) => item.engagement_id).join(", ")
                        : "Chưa có phân công"}
                    </td>
                    <td>
                      {client.engagements?.length
                        ? [...new Set(client.engagements.flatMap((item) => item.my_roles || []))].join(", ")
                        : "—"}
                    </td>
                  </tr>
                ))}
                {filtered.length === 0 && (
                  <tr><td colSpan={5} className="empty">Không có khách hàng trong phạm vi truy cập.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
