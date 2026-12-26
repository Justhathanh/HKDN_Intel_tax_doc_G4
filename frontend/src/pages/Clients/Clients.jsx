import React, { useEffect, useMemo, useState } from "react";
import SearchForm from "../../components/SearchForm";
import { matchesSearch } from "../../components/search.js";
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

  const filtered = useMemo(() => clients.filter(client => matchesSearch(search, client.name, client.tax_id, client.id)), [clients, search]);

  return (
    <section>
      <div className="enterprise-heading">
        <div>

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
          <span>Khách hàng có Engagement</span>
          <strong>{loading ? "—" : clients.filter(client => client.engagements?.length).length}</strong>
        </div>
      </div>

      <div className="panel">
        <div className="client-toolbar">
          <h2>Danh sách khách hàng</h2>
          <SearchForm value={search} onSearch={setSearch} disabled={loading}
            label="Tìm khách hàng" placeholder="Tên công ty, mã số thuế…" />
        </div>

        {loading && <p className="empty">Đang tải khách hàng…</p>}
        {error && <div className="notice" role="alert">{error}</div>}
        {!loading && !error && (
          <div className="client-table-wrapper">
            <table className="client-table ux-card-table" role="table">
              <thead role="rowgroup">
                <tr role="row">
                  <th role="columnheader" scope="col">STT</th>
                  <th role="columnheader" scope="col">Khách hàng</th>
                  <th role="columnheader" scope="col">Mã số thuế</th>
                  <th role="columnheader" scope="col">Engagement</th>
                  <th role="columnheader" scope="col">Vai trò được cấp</th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                {filtered.map((client, index) => (
                  <tr role="row" key={client.id}>
                    <td role="cell" data-label="STT">{index + 1}</td>
                    <td role="cell" data-label="Khách hàng"><strong>{client.name}</strong></td>
                    <td role="cell" data-label="Mã số thuế">{client.tax_id}</td>
                    <td role="cell" data-label="Engagement">
                      {client.engagements?.length
                        ? client.engagements.map((item) => item.engagement_id).join(", ")
                        : "Chưa có phân công"}
                    </td>
                    <td role="cell" data-label="Vai trò được cấp">
                      {client.engagements?.length
                        ? [...new Set(client.engagements.flatMap((item) => item.my_roles || []))].join(", ")
                        : "—"}
                    </td>
                  </tr>
                ))}
                {filtered.length === 0 && (
                  <tr role="row"><td role="cell" colSpan={5} className="empty">Không tìm thấy khách hàng phù hợp.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
