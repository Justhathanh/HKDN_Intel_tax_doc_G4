import React, { useEffect, useState } from "react";
import { listClients } from "../../services/clientService";
import { getManagerEngagementStatus } from "../../services/approvalService";

export default function Engagements({ me }) {
  const [clients, setClients] = useState([]);
  const [batchCounts, setBatchCounts] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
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
        if (active) { setClients(rows || []); setBatchCounts(Object.fromEntries(counts)); }
      } catch (err) { if (active) setError(err.message || "Không tải được Engagement."); }
      finally { if (active) setLoading(false); }
    }
    load();
    return () => { active = false; };
  }, [me]);

  const scopes = me?.engagements || [];
  const names = new Map(clients.map((client) => [client.id, client.name]));
  return <section>
    <div className="enterprise-heading"><div><div className="eyebrow">CLIENT & ENGAGEMENT SCOPE</div>
      <h1>Engagement</h1><p className="muted">Danh sách phạm vi công việc và vai trò được cấp cho tài khoản hiện tại.</p></div></div>
    {error && <div className="notice error" role="alert">{error}</div>}
    {loading ? <p className="empty">Đang tải dữ liệu phân công...</p> : !scopes.length ?
      <div className="panel"><p className="empty">Tài khoản chưa có Engagement được phân công. Việc tạo Engagement và cấp quyền thuộc chức năng quản trị hệ thống.</p></div> :
      <div className="panel"><div className="manager-approval-table-wrap"><table className="manager-approval-table">
        <thead><tr><th>Khách hàng</th><th>Client ID</th><th>Engagement ID</th><th>Vai trò</th><th>Batch</th><th>Chứng từ</th></tr></thead>
        <tbody>{scopes.map((scope) => {
          const data = batchCounts[`${scope.client_id}:${scope.engagement_id}`];
          return <tr key={`${scope.client_id}:${scope.engagement_id}`}>
            <td>{scope.client_name || names.get(scope.client_id) || scope.client_id}</td>
            <td>{scope.client_id}</td><td><strong>{scope.engagement_id}</strong></td>
            <td>{(scope.roles || []).join(", ") || "—"}</td>
            <td>{data?.batches?.length ?? "—"}</td><td>{data?.total ?? "—"}</td>
          </tr>;
        })}</tbody></table></div></div>}
  </section>;
}
