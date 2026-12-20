import React, { useEffect, useMemo, useState } from "react";
import { apiRequest } from "../../services/api";
import { listClients } from "../../services/clientService";

export default function Clients({ me }) {
  const [clients, setClients] = useState([]);
  const [entities, setEntities] = useState({});
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [clientName, setClientName] = useState("");
  const [clientTaxId, setClientTaxId] = useState("");
  const [entityClientId, setEntityClientId] = useState("");
  const [entityName, setEntityName] = useState("");
  const [entityTaxId, setEntityTaxId] = useState("");

  const permissions = me?.system_permissions || [];
  const canCreateClient = permissions.includes("client.create");
  const canManageEntities = permissions.includes("entity.manage");

  async function load() {
    setLoading(true);
    setError("");
    try {
      const rows = await listClients();
      const list = Array.isArray(rows) ? rows : [];
      setClients(list);
      if (!entityClientId) setEntityClientId(list[0]?.id || "");
      if (canManageEntities) {
        const results = await Promise.allSettled(list.map(async (client) => ({
          id: client.id,
          rows: await apiRequest(`/clients/${encodeURIComponent(client.id)}/entities`),
        })));
        const next = {};
        results.forEach((result) => {
          if (result.status === "fulfilled") next[result.value.id] = result.value.rows || [];
        });
        setEntities(next);
        if (results.some((result) => result.status === "rejected")) {
          setError("Một số danh sách pháp nhân chưa tải được.");
        }
      }
    } catch (err) {
      setError(err.message || "Không tải được khách hàng.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, [canManageEntities]);

  const filtered = useMemo(() => {
    const keyword = search.trim().toLocaleLowerCase("vi");
    if (!keyword) return clients;
    return clients.filter((client) =>
      `${client.name} ${client.tax_id} ${client.id}`.toLocaleLowerCase("vi").includes(keyword)
    );
  }, [clients, search]);

  async function createClient(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await apiRequest("/clients", {
        method: "POST",
        body: JSON.stringify({ name: clientName.trim(), tax_id: clientTaxId.trim() }),
      });
      setClientName("");
      setClientTaxId("");
      setNotice("Đã tạo khách hàng và pháp nhân mặc định.");
      await load();
    } catch (err) {
      setError(err.message || "Không tạo được khách hàng.");
    } finally {
      setBusy(false);
    }
  }

  async function createEntity(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await apiRequest(`/clients/${encodeURIComponent(entityClientId)}/entities`, {
        method: "POST",
        body: JSON.stringify({ legal_name: entityName.trim(), tax_id: entityTaxId.trim() }),
      });
      setEntityName("");
      setEntityTaxId("");
      setNotice("Đã thêm pháp nhân và MST.");
      await load();
    } catch (err) {
      setError(err.message || "Không thêm được pháp nhân.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section>
      <div className="enterprise-heading">
        <div>
          <div className="eyebrow">THTAX WORKSPACE</div>
          <h1>Quản lý khách hàng</h1>
          <p className="muted">Danh sách khách hàng trong phạm vi tài khoản được cấp quyền.</p>
        </div>
        <button className="secondary" type="button" onClick={load} disabled={loading}>Làm mới</button>
      </div>

      {error && <div className="notice" role="alert">{error}</div>}
      {notice && <div className="notice" role="status">{notice}</div>}

      {canCreateClient && (
        <div className="panel" style={{ marginBottom: 16 }}>
          <h2>Tạo khách hàng</h2>
          <form onSubmit={createClient} style={{ display: "grid", gridTemplateColumns: "1fr 1fr auto", gap: 10, alignItems: "end" }}>
            <label>Tên doanh nghiệp<input value={clientName} onChange={(e) => setClientName(e.target.value)} required maxLength={255} /></label>
            <label>Mã số thuế<input value={clientTaxId} onChange={(e) => setClientTaxId(e.target.value)} required maxLength={20} /></label>
            <button type="submit" disabled={busy || !clientName.trim() || !clientTaxId.trim()}>Tạo khách hàng</button>
          </form>
        </div>
      )}

      {canManageEntities && (
        <div className="panel" style={{ marginBottom: 16 }}>
          <h2>Thêm pháp nhân / MST</h2>
          <form onSubmit={createEntity} style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr auto", gap: 10, alignItems: "end" }}>
            <label>Khách hàng<select value={entityClientId} onChange={(e) => setEntityClientId(e.target.value)} required>
              <option value="">Chọn khách hàng</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.name}</option>)}
            </select></label>
            <label>Tên pháp nhân<input value={entityName} onChange={(e) => setEntityName(e.target.value)} required maxLength={255} /></label>
            <label>Mã số thuế<input value={entityTaxId} onChange={(e) => setEntityTaxId(e.target.value)} required maxLength={20} /></label>
            <button type="submit" disabled={busy || !entityClientId || !entityName.trim() || !entityTaxId.trim()}>Thêm pháp nhân</button>
          </form>
        </div>
      )}

      <div className="client-stats">
        <div className="client-stat"><span>Tổng khách hàng được phép truy cập</span><strong>{loading ? "—" : clients.length}</strong></div>
        <div className="client-stat"><span>Engagement được phân công</span><strong>{loading ? "—" : clients.reduce((sum, item) => sum + (item.engagements?.length || 0), 0)}</strong></div>
        <div className="client-stat"><span>Nguồn dữ liệu</span><strong style={{ fontSize: 18 }}>Backend</strong></div>
      </div>

      <div className="panel">
        <div className="client-toolbar">
          <h2>Danh sách khách hàng</h2>
          <input className="client-search" placeholder="Tìm tên công ty, mã số thuế..." value={search} onChange={(event) => setSearch(event.target.value)} />
        </div>
        {loading && <p className="empty">Đang tải dữ liệu từ Backend...</p>}
        {!loading && (
          <div className="client-table-wrapper">
            <table className="client-table">
              <thead><tr><th>STT</th><th>Khách hàng</th><th>Mã số thuế</th><th>Engagement</th><th>Vai trò được cấp</th></tr></thead>
              <tbody>
                {filtered.map((client, index) => (
                  <tr key={client.id}>
                    <td>{index + 1}</td><td><strong>{client.name}</strong></td><td>{client.tax_id}</td>
                    <td>{client.engagements?.length ? client.engagements.map((item) => item.engagement_id).join(", ") : "Chưa có phân công"}</td>
                    <td>{client.engagements?.length ? [...new Set(client.engagements.flatMap((item) => item.my_roles || []))].join(", ") : "—"}</td>
                  </tr>
                ))}
                {filtered.length === 0 && <tr><td colSpan={5} className="empty">Không có khách hàng trong phạm vi truy cập.</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {canManageEntities && clients.map((client) => (
        <div className="panel" key={`entities-${client.id}`} style={{ marginTop: 14 }}>
          <h3>{client.name} — Pháp nhân</h3>
          {(entities[client.id] || []).length ? (entities[client.id] || []).map((entity) => (
            <div key={entity.id} style={{ display: "flex", justifyContent: "space-between", padding: "8px 0", borderTop: "1px solid #e2e8f0" }}>
              <strong>{entity.legal_name}</strong><span>MST: {entity.tax_id} · {entity.is_active ? "Đang hoạt động" : "Ngừng hoạt động"}</span>
            </div>
          )) : <p className="empty">Chưa có dữ liệu pháp nhân hoặc chưa tải được.</p>}
        </div>
      ))}
    </section>
  );
}
