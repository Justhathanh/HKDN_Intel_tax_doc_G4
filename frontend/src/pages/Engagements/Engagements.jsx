import React, { useEffect, useState } from "react";
import { apiRequest } from "../../services/api";

export default function EngagementsPage() {
  const [clients, setClients] = useState([]);
  const [clientId, setClientId] = useState("");
  const [code, setCode] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function load() {
    setLoading(true);
    setError("");
    try {
      const rows = await apiRequest("/clients");
      setClients(Array.isArray(rows) ? rows : []);
      setClientId((current) => current || rows?.[0]?.id || "");
    } catch (err) {
      setError(err.message || "Không tải được khách hàng và engagement.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  async function create(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await apiRequest("/admin/engagements", {
        method: "POST",
        body: JSON.stringify({ client_id: clientId, code: code.trim() }),
      });
      setCode("");
      setNotice("Đã tạo engagement.");
      await load();
    } catch (err) {
      setError(err.message || "Không tạo được engagement.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section>
      <div className="enterprise-heading">
        <div><div className="eyebrow">SYSTEM ADMINISTRATION</div><h1>Quản lý Engagement</h1>
          <p className="muted">Tạo phạm vi công việc theo từng khách hàng. Việc cấp role được quản lý tại màn hình Phân quyền.</p></div>
        <button className="secondary" onClick={load} disabled={loading}>Làm mới</button>
      </div>
      {error && <div className="notice" role="alert">{error}</div>}
      {notice && <div className="notice" role="status">{notice}</div>}
      <div className="panel" style={{ marginBottom: 16 }}>
        <h2>Tạo Engagement</h2>
        <form onSubmit={create} style={{ display: "grid", gridTemplateColumns: "minmax(220px,1fr) minmax(180px,1fr) auto", gap: 10, alignItems: "end" }}>
          <label>Khách hàng<select value={clientId} onChange={(e) => setClientId(e.target.value)} required disabled={loading}>
            <option value="">Chọn khách hàng</option>{clients.map((c) => <option key={c.id} value={c.id}>{c.name} · {c.tax_id}</option>)}
          </select></label>
          <label>Mã Engagement<input value={code} onChange={(e) => setCode(e.target.value)} maxLength={64} required placeholder="Ví dụ: E1-2027" /></label>
          <button type="submit" disabled={busy || loading || !clientId || !code.trim()}>{busy ? "Đang tạo..." : "Tạo Engagement"}</button>
        </form>
      </div>
      <div className="panel">
        <h2>Engagement hiện có</h2>
        {loading ? <p className="empty">Đang tải...</p> : clients.map((client) => (
          <div key={client.id} style={{ padding: "12px 0", borderBottom: "1px solid #e2e8f0" }}>
            <strong>{client.name}</strong> <small>· MST {client.tax_id}</small>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 8 }}>
              {(client.engagements || []).map((eng) => <span key={eng.engagement_id} className="tag">{eng.engagement_id}</span>)}
              {!client.engagements?.length && <small>Chưa có engagement</small>}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
