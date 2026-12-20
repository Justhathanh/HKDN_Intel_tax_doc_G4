import React, { useEffect, useMemo, useState } from "react";
import { apiRequest } from "../../services/api";

const roleNames = {
  requester: "Requester — tiếp nhận và phân loại hồ sơ",
  reviewer: "Reviewer — kiểm tra, chỉnh sửa và gửi kết quả",
  engagement_manager: "Engagement Manager — duyệt và quản lý hồ sơ",
};

export default function PermissionsPage() {
  const [clients, setClients] = useState([]);
  const [grants, setGrants] = useState([]);
  const [clientId, setClientId] = useState("");
  const [engagementId, setEngagementId] = useState("");
  const [userId, setUserId] = useState("");
  const [role, setRole] = useState("requester");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const selectedClient = useMemo(() => clients.find((c) => c.id === clientId), [clients, clientId]);
  const engagements = selectedClient?.engagements || [];

  async function load() {
    setLoading(true);
    setError("");
    try {
      const [clientRows, grantRows] = await Promise.all([
        apiRequest("/clients"),
        apiRequest("/admin/engagement-roles"),
      ]);
      setClients(Array.isArray(clientRows) ? clientRows : []);
      setGrants(Array.isArray(grantRows) ? grantRows : []);
      setClientId((current) => current || clientRows?.[0]?.id || "");
    } catch (err) {
      setError(err.message || "Không tải được dữ liệu phân quyền.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  useEffect(() => {
    if (!engagements.some((item) => item.engagement_id === engagementId)) {
      setEngagementId(engagements[0]?.engagement_id || "");
    }
  }, [clientId, engagements, engagementId]);

  async function grant(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await apiRequest("/admin/engagement-roles", {
        method: "POST",
        body: JSON.stringify({ user_id: userId.trim(), client_id: clientId, engagement_id: engagementId, role }),
      });
      setUserId("");
      setNotice("Đã cấp role cho tài khoản.");
      await load();
    } catch (err) {
      setError(err.message || "Không cấp được role.");
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id) {
    if (!window.confirm("Thu hồi quyền của tài khoản này?")) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await apiRequest(`/admin/engagement-roles/${id}`, { method: "DELETE" });
      setNotice("Đã thu hồi role.");
      await load();
    } catch (err) {
      setError(err.message || "Không thu hồi được role.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section>
      <div className="enterprise-heading">
        <div><div className="eyebrow">SYSTEM ADMINISTRATION</div><h1>Phân quyền người dùng</h1>
          <p className="muted">Role được cấp theo cặp Client + Engagement; Backend xác thực quyền ở từng API.</p></div>
        <button className="secondary" onClick={load} disabled={loading}>Làm mới</button>
      </div>
      {error && <div className="notice" role="alert">{error}</div>}
      {notice && <div className="notice" role="status">{notice}</div>}
      <div className="panel" style={{ marginBottom: 16 }}>
        <h2>Cấp quyền mới</h2>
        <form onSubmit={grant} style={{ display: "grid", gridTemplateColumns: "repeat(4,minmax(150px,1fr)) auto", gap: 10, alignItems: "end" }}>
          <label>User ID / sub (định danh trong /me.user_id)<input value={userId} onChange={(e) => setUserId(e.target.value)} maxLength={128} required placeholder="username" /></label>
          <label>Khách hàng<select value={clientId} onChange={(e) => setClientId(e.target.value)} required>
            <option value="">Chọn khách hàng</option>{clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select></label>
          <label>Engagement<select value={engagementId} onChange={(e) => setEngagementId(e.target.value)} required>
            <option value="">Chọn engagement</option>{engagements.map((e) => <option key={e.engagement_id} value={e.engagement_id}>{e.engagement_id}</option>)}
          </select></label>
          <label>Vai trò<select value={role} onChange={(e) => setRole(e.target.value)}>
            {Object.entries(roleNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          <button type="submit" disabled={busy || loading || !userId.trim() || !clientId || !engagementId}>{busy ? "Đang lưu..." : "Cấp quyền"}</button>
        </form>
        <p className="muted" style={{ fontSize: 12 }}>Không có API tự cấp system role administrator. Quyền administrator cấp bằng script quản trị có kiểm soát.</p>
      </div>
      <div className="panel">
        <h2>Quyền đang có hiệu lực ({grants.length})</h2>
        {loading ? <p className="empty">Đang tải...</p> : grants.length === 0 ? <p className="empty">Chưa có phân quyền.</p> : (
          <div className="scroll"><table className="thtax-table"><thead><tr><th>Tài khoản</th><th>Khách hàng</th><th>Engagement</th><th>Role</th><th>Người cấp</th><th>Thao tác</th></tr></thead>
            <tbody>{grants.map((g) => <tr key={g.id}><td>{g.user_id}</td><td>{clients.find((c) => c.id === g.client_id)?.name || g.client_id}</td><td>{g.engagement_id}</td><td>{roleNames[g.role] || g.role}</td><td>{g.granted_by}</td><td><button className="secondary" disabled={busy} onClick={() => revoke(g.id)}>Thu hồi</button></td></tr>)}</tbody>
          </table></div>
        )}
      </div>
    </section>
  );
}
