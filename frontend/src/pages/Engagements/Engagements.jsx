import React, { useEffect, useMemo, useState } from "react";
import { apiRequest } from "../../services/api";
import { listClients } from "../../services/clientService";
import { getManagerEngagementStatus } from "../../services/approvalService";

const ROLES = [
  ["requester", "Requester"], ["reviewer", "Reviewer"], ["engagement_manager", "Engagement Manager"],
];

export default function Engagements({ me }) {
  const [clients, setClients] = useState([]);
  const [grants, setGrants] = useState([]);
  const [batchCounts, setBatchCounts] = useState({});
  const [clientId, setClientId] = useState("");
  const [engagementCode, setEngagementCode] = useState("");
  const [grantClientId, setGrantClientId] = useState("");
  const [grantEngagementId, setGrantEngagementId] = useState("");
  const [userId, setUserId] = useState("");
  const [role, setRole] = useState("requester");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const canManage = (me?.system_permissions || []).includes("engagement.manage");
  const canGrant = (me?.system_permissions || []).includes("role.grant");

  async function load() {
    setLoading(true); setError("");
    try {
      const rows = await listClients();
      const scopes = me?.engagements || [];
      const counts = await Promise.all(scopes.map(async (scope) => {
        try {
          const result = await getManagerEngagementStatus(scope.client_id, scope.engagement_id);
          return [`${scope.client_id}:${scope.engagement_id}`, result];
        } catch { return [`${scope.client_id}:${scope.engagement_id}`, null]; }
      }));
      let roleRows = [];
      if (canGrant) roleRows = await apiRequest("/admin/engagement-roles?include_revoked=false");
      setClients(rows || []);
      setBatchCounts(Object.fromEntries(counts));
      setGrants(roleRows);
      if (!clientId && rows?.length) setClientId(rows[0].id);
      if (!grantClientId && rows?.length) setGrantClientId(rows[0].id);
    } catch (err) { setError(err.message || "Không tải được Engagement."); }
    finally { setLoading(false); }
  }

  useEffect(() => { load(); }, [me]);

  const engagementOptions = useMemo(() => clients.flatMap((client) =>
    (client.engagements || []).map((engagement) => ({
      client_id: client.id, client_name: client.name, engagement_id: engagement.engagement_id,
    }))
  ), [clients]);
  const grantEngagements = engagementOptions.filter((item) => item.client_id === grantClientId);
  const names = new Map(clients.map((client) => [client.id, client.name]));

  async function createEngagement(event) {
    event.preventDefault();
    if (!clientId || !engagementCode.trim() || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await apiRequest("/admin/engagements", {
        method: "POST", body: JSON.stringify({ client_id: clientId, code: engagementCode.trim() }),
      });
      setNotice("Đã tạo Engagement.");
      setEngagementCode("");
      await load();
    } catch (err) { setError(err.message || "Không thể tạo Engagement."); }
    finally { setBusy(false); }
  }

  async function grantRole(event) {
    event.preventDefault();
    if (!grantClientId || !grantEngagementId || !userId.trim() || !role || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await apiRequest("/admin/engagement-roles", {
        method: "POST",
        body: JSON.stringify({
          user_id: userId.trim(), client_id: grantClientId,
          engagement_id: grantEngagementId, role,
        }),
      });
      setNotice(`Đã cấp vai trò ${role} cho ${userId.trim()}.`);
      setUserId("");
      await load();
    } catch (err) { setError(err.message || "Không thể cấp vai trò."); }
    finally { setBusy(false); }
  }

  async function revokeRole(grant) {
    if (busy || !window.confirm(`Thu hồi vai trò ${grant.role} của ${grant.user_id}?`)) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await apiRequest(`/admin/engagement-roles/${grant.id}`, { method: "DELETE" });
      setNotice("Đã thu hồi vai trò; lịch sử phân quyền được giữ lại.");
      await load();
    } catch (err) { setError(err.message || "Không thể thu hồi vai trò."); }
    finally { setBusy(false); }
  }

  return <section>
    <div className="enterprise-heading"><div><div className="eyebrow">CLIENT & ENGAGEMENT SCOPE</div>
      <h1>Engagement</h1><p className="muted">{canManage
        ? "Quản lý Engagement và phân công vai trò theo từng khách hàng."
        : "Danh sách phạm vi công việc và vai trò được cấp cho tài khoản hiện tại."}</p></div>
      <button className="secondary" type="button" onClick={load} disabled={loading || busy}>Làm mới</button>
    </div>
    {error && <div className="notice error" role="alert">{error}</div>}
    {notice && <div className="notice success" role="status">{notice}</div>}
    {loading ? <p className="empty">Đang tải dữ liệu phân công...</p> : <>
      {canManage && <div className="panel">
        <h2>Tạo Engagement</h2>
        <form className="manager-approval-actions" onSubmit={createEngagement}>
          <label>Khách hàng<select value={clientId} onChange={(event) => setClientId(event.target.value)} required>
            <option value="">Chọn khách hàng</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.name} · {client.tax_id}</option>)}
          </select></label>
          <label>Mã Engagement<input value={engagementCode} onChange={(event) => setEngagementCode(event.target.value)}
            maxLength={64} placeholder="VD: ENG-2026-001" required /></label>
          <button type="submit" disabled={busy || !clientId || !engagementCode.trim()}>Tạo Engagement</button>
        </form>
      </div>}
      <div className="panel">
        <h2>{canManage ? "Danh sách Engagement" : "Engagement được phân công"}</h2>
        {!engagementOptions.length ? <p className="empty">Chưa có Engagement trong phạm vi tài khoản.</p> :
          <div className="manager-approval-table-wrap"><table className="manager-approval-table">
            <thead><tr><th>Khách hàng</th><th>Client ID</th><th>Engagement ID</th><th>Vai trò</th><th>Batch</th><th>Chứng từ</th></tr></thead>
            <tbody>{engagementOptions.map((item) => {
              const scope = (me?.engagements || []).find((entry) => entry.client_id === item.client_id && entry.engagement_id === item.engagement_id);
              const data = batchCounts[`${item.client_id}:${item.engagement_id}`];
              return <tr key={`${item.client_id}:${item.engagement_id}`}>
                <td>{item.client_name}</td><td>{item.client_id}</td><td><strong>{item.engagement_id}</strong></td>
                <td>{canManage ? (scope?.roles || []).join(", ") || "Quản trị" : (scope?.roles || []).join(", ") || "—"}</td>
                <td>{data?.batches?.length ?? "—"}</td><td>{data?.total ?? "—"}</td>
              </tr>;
            })}</tbody></table></div>}
      </div>
      {canGrant && <div className="panel">
        <h2>Cấp vai trò trong Engagement</h2>
        <form className="manager-approval-filters" onSubmit={grantRole}>
          <label>Khách hàng<select value={grantClientId} onChange={(event) => {
            const next = event.target.value; setGrantClientId(next);
            setGrantEngagementId(engagementOptions.find((item) => item.client_id === next)?.engagement_id || "");
          }} required><option value="">Chọn khách hàng</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.name}</option>)}</select></label>
          <label>Engagement<select value={grantEngagementId} onChange={(event) => setGrantEngagementId(event.target.value)} required>
            <option value="">Chọn Engagement</option>{grantEngagements.map((item) => <option key={item.engagement_id} value={item.engagement_id}>{item.engagement_id}</option>)}
          </select></label>
          <label>User ID<input value={userId} onChange={(event) => setUserId(event.target.value)} maxLength={128} placeholder="Tên tài khoản" required /></label>
          <label>Vai trò<select value={role} onChange={(event) => setRole(event.target.value)}>
            {ROLES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          <button type="submit" disabled={busy || !grantEngagementId || !userId.trim()}>Cấp vai trò</button>
        </form>
        <h3>Vai trò đang hiệu lực</h3>
        {!grants.length ? <p className="empty">Chưa có phân quyền Engagement.</p> :
          <div className="manager-approval-table-wrap"><table className="manager-approval-table">
            <thead><tr><th>User ID</th><th>Khách hàng</th><th>Engagement</th><th>Vai trò</th><th>Người cấp</th><th></th></tr></thead>
            <tbody>{grants.map((grant) => <tr key={grant.id}><td>{grant.user_id}</td>
              <td>{names.get(grant.client_id) || grant.client_id}</td><td>{grant.engagement_id}</td><td>{grant.role}</td><td>{grant.granted_by}</td>
              <td><button className="secondary" type="button" disabled={busy} onClick={() => revokeRole(grant)}>Thu hồi</button></td>
            </tr>)}</tbody></table></div>}
      </div>}
    </>}
  </section>;
}
