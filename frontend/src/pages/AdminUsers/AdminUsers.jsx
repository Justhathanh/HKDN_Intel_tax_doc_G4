import React, { useEffect, useState } from "react";
import { apiRequest } from "../../services/api";
import { listClients } from "../../services/clientService";
import { roleLabels } from "../../auth/permissions";
import "../../styles/adminUsers.css";

const empty = { user_id: "", display_name: "", password: "", role: "requester", client_id: "", engagement_id: "" };
const label = (role) => roleLabels[role] || role;
const time = (value) => value ? new Date(value).toLocaleString("vi-VN") : "—";

function Scope({ value, onChange, clients }) {
  const engagements = clients.find(c => c.id === value.client_id)?.engagements || [];
  return <>
    <label>Khách hàng
      <select value={value.client_id} required onChange={e => onChange({ ...value, client_id: e.target.value, engagement_id: "" })}>
        <option value="">Chọn khách hàng</option>
        {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
      </select>
    </label>
    <label>Engagement
      <select value={value.engagement_id} required onChange={e => onChange({ ...value, engagement_id: e.target.value })}>
        <option value="">Chọn Engagement</option>
        {engagements.map(e => <option key={e.engagement_id} value={e.engagement_id}>{e.engagement_id}</option>)}
      </select>
    </label>
  </>;
}

export default function AdminUsers({ me }) {
  const [data, setData] = useState(null);
  const [clients, setClients] = useState([]);
  const [audit, setAudit] = useState([]);
  const [history, setHistory] = useState([]);
  const [offset, setOffset] = useState(0);
  const limit = 50;
  const [form, setForm] = useState(empty);
  const [selectedId, setSelectedId] = useState("");
  const [editName, setEditName] = useState("");
  const [grant, setGrant] = useState({ role: "reviewer", client_id: "", engagement_id: "" });
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [tab, setTab] = useState("users");
  const canManage = (me?.system_permissions || []).includes("user.manage");
  const roles = Object.keys(data?.role_permissions || {});
  const selected = data?.items.find(u => u.user_id === selectedId);
  const names = new Map(clients.map(c => [c.id, c.name]));

  async function load(page = offset) {
    setLoading(true);
    try {
      const [users, cs, events, grants] = await Promise.all([
        apiRequest(`/admin/users?limit=${limit}&offset=${page}`), listClients(),
        apiRequest("/admin/system-audit?limit=100"), apiRequest("/admin/engagement-roles?include_revoked=true"),
      ]);
      setData(users); setClients(cs); setAudit(events); setHistory(grants); setOffset(page);
    } catch (e) { setError(String(e.message || "Không tải được dữ liệu quản trị.")); }
    finally { setLoading(false); }
  }
  useEffect(() => { if (canManage) load(0); }, [canManage]);

  async function mutate(fn, message) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await fn();
      setNotice(message);
      await load();
    } catch (e) { setError(String(e.message || "Thao tác thất bại.")); }
    finally { setBusy(false); }
  }
  function choose(u) {
    setSelectedId(u.user_id);
    setEditName(u.display_name || "");
    setGrant({ role: "reviewer", client_id: "", engagement_id: "" });
  }
  async function create(event) {
    event.preventDefault();
    const payload = { user_id: form.user_id.trim(), display_name: form.display_name.trim() || null, role: form.role || null };
    if (data.auth_mode === "password") payload.password = form.password;
    if (form.role) Object.assign(payload, { client_id: form.client_id, engagement_id: form.engagement_id });
    // Clear the password immediately; never display it in status or localStorage.
    setForm(f => ({ ...f, password: "" }));
    await mutate(async () => {
      await apiRequest("/admin/users", { method: "POST", body: JSON.stringify(payload) });
      setForm(empty);
    }, "Đã tạo tài khoản.");
  }
  function saveProfile(event) {
    event.preventDefault();
    mutate(() => apiRequest(`/admin/users/${encodeURIComponent(selectedId)}`, {
      method: "PATCH", body: JSON.stringify({ display_name: editName.trim() || null }),
    }), "Đã cập nhật hồ sơ.");
  }
  function changeStatus() {
    if (!window.confirm(`${selected.is_active ? "Khóa" : "Mở khóa"} tài khoản ${selected.user_id}? Các token cũ sẽ không dùng lại được.`)) return;
    mutate(() => apiRequest(`/admin/users/${encodeURIComponent(selectedId)}/status`, {
      method: "PATCH", body: JSON.stringify({ is_active: !selected.is_active }),
    }), "Đã cập nhật trạng thái.");
  }
  function giveRole(event) {
    event.preventDefault();
    mutate(() => apiRequest("/admin/engagement-roles", {
      method: "POST", body: JSON.stringify({ ...grant, user_id: selectedId }),
    }), "Đã cấp vai trò theo phạm vi.");
  }
  function revoke(item) {
    if (!window.confirm(`Thu hồi ${item.role} trong ${item.engagement_id}?`)) return;
    mutate(() => apiRequest(`/admin/engagement-roles/${item.id}`, { method: "DELETE" }), "Đã thu hồi vai trò.");
  }

  if (!canManage) return <div className="notice" role="alert">Bạn không có quyền quản trị tài khoản.</div>;
  return <section className="g107-admin">
    <div className="enterprise-heading">
      <div><h1>Quản trị tài khoản & phân quyền</h1><p className="muted">Quản lý định danh, trạng thái và phạm vi truy cập theo policy của hệ thống.</p></div>
      <button className="secondary" disabled={busy || loading} onClick={() => { setError(""); load(); }}>Làm mới</button>
    </div>
    {error && <div className="notice error" role="alert">{error}</div>}
    {notice && <div className="notice success" role="status">{notice}</div>}
    <div className="g107-tabs">
      <button className={tab === "users" ? "" : "secondary"} onClick={() => setTab("users")}>Tài khoản</button>
      <button className={tab === "audit" ? "" : "secondary"} onClick={() => setTab("audit")}>Nhật ký quản trị</button>
      <button className={tab === "policy" ? "" : "secondary"} onClick={() => setTab("policy")}>Chính sách quyền</button>
    </div>
    {loading && !data && <p className="empty">Đang tải dữ liệu...</p>}
    {data && tab === "users" && <>
      <div className="panel">
        <h2>Tạo tài khoản</h2>
        <p className="muted">{data.auth_mode === "oidc" ? "Đăng ký định danh THTAX đã được tạo tại Keycloak. Mật khẩu và MFA do Keycloak quản lý." : "Tạo tài khoản đăng nhập nội bộ. Mật khẩu tối thiểu 12 ký tự."}</p>
        <form onSubmit={create} className="g107-form">
          <label>Tên đăng nhập<input value={form.user_id} maxLength={128} required autoComplete="off" onChange={e => setForm({ ...form, user_id: e.target.value })}/></label>
          <label>Tên hiển thị<input value={form.display_name} maxLength={255} onChange={e => setForm({ ...form, display_name: e.target.value })}/></label>
          {data.auth_mode === "password" && <label>Mật khẩu ban đầu<input type="password" autoComplete="new-password" minLength={12} maxLength={128} required value={form.password} onChange={e => setForm({ ...form, password: e.target.value })}/></label>}
          <label>Vai trò ban đầu<select value={form.role} onChange={e => setForm({ ...form, role: e.target.value, client_id:"", engagement_id:"" })}>
            {roles.map(r => <option key={r} value={r}>{label(r)}</option>)}
            <option value="">Chưa cấp vai trò</option>
          </select></label>
          {form.role && <Scope value={form} onChange={setForm} clients={clients}/>}
          <button type="submit" disabled={busy || loading}>Tạo tài khoản</button>
        </form>
        <p className="muted">Tài khoản nghiệp vụ phải được gán Role và Engagement ngay khi tạo. Administrator hệ thống chỉ được cấp bởi người vận hành qua công cụ được phê duyệt.</p>
      </div>
      <div className="panel">
        <h2>Danh sách tài khoản ({data.total})</h2>
        <div className="scroll"><table className="thtax-table">
          <thead><tr><th>Tên đăng nhập</th><th>Tên hiển thị</th><th>Role</th><th>Trạng thái</th><th>Quản lý</th></tr></thead>
          <tbody>{data.items.map(u => <tr key={u.user_id}>
            <td><strong>{u.user_id}</strong>{u.user_id === me.user_id && <div className="muted">Bạn</div>}</td>
            <td>{u.display_name || "—"}</td>
            <td>{[...new Set([...u.system_roles, ...u.engagement_roles.map(r => r.role)])].map(label).join(", ") || "Chưa cấp"}</td>
            <td>{u.is_active ? "Đang hoạt động" : "Đã khóa"}</td>
            <td><button className="secondary" type="button" disabled={busy || loading} onClick={() => choose(u)}>Chi tiết</button></td>
          </tr>)}</tbody>
        </table></div>
        {!data.items.length && <p className="empty">Chưa có tài khoản.</p>}
        <div className="g107-tabs"><button className="secondary" disabled={busy || loading || offset === 0} onClick={() => load(offset - limit)}>Trước</button>
          <button className="secondary" disabled={busy || loading || offset + limit >= data.total} onClick={() => load(offset + limit)}>Tiếp</button></div>
      </div>
      {selected && <div className="panel">
        <h2>Quản lý: {selected.user_id}</h2>
        <form className="g107-form" onSubmit={saveProfile}>
          <label>Tên hiển thị<input maxLength={255} value={editName} onChange={e => setEditName(e.target.value)}/></label>
          <button type="submit" disabled={busy || loading}>Lưu thông tin</button>
          <button className="secondary" type="button" disabled={busy || loading || selectedId === me.user_id || (selected.is_active && selected.system_roles.includes("administrator"))} onClick={changeStatus}>{selected.is_active ? "Khóa tài khoản" : "Mở khóa tài khoản"}</button>
        </form>
        <h3>Vai trò cấp hệ thống</h3>
        <p>{selected.system_roles.map(label).join(", ") || "Không có"}</p>
        <p className="muted">{selected.system_permissions.join(", ") || "—"}</p>
        <h3>Vai trò theo Engagement</h3>
        <div className="scroll"><table className="thtax-table">
          <thead><tr><th>Khách hàng</th><th>Engagement</th><th>Vai trò</th><th>Quyền</th><th></th></tr></thead>
          <tbody>{selected.engagement_roles.map(r => <tr key={r.id}><td>{names.get(r.client_id) || r.client_id}</td><td>{r.engagement_id}</td><td>{label(r.role)}</td><td>{r.permissions.join(", ")}</td><td><button className="secondary" disabled={busy || loading} onClick={() => revoke(r)}>Thu hồi</button></td></tr>)}</tbody>
        </table></div>
        {!selected.engagement_roles.length && <p className="empty">Chưa có quyền nghiệp vụ.</p>}
        {selected.is_active && selectedId !== me.user_id && <form className="g107-form" onSubmit={giveRole}>
          <label>Vai trò<select value={grant.role} onChange={e => setGrant({ ...grant, role:e.target.value })}>{roles.map(r => <option key={r} value={r}>{label(r)}</option>)}</select></label>
          <Scope value={grant} onChange={setGrant} clients={clients}/>
          <button type="submit" disabled={busy || loading}>Cấp vai trò</button>
        </form>}
      </div>}
    </>}
    {data && tab === "audit" && <>
      <div className="panel">
        <h2>100 sự kiện quản trị hệ thống gần nhất</h2>
        <div className="scroll"><table className="thtax-table"><thead><tr><th>Thời gian</th><th>Actor</th><th>Tài khoản</th><th>Hành động</th><th>Kết quả</th><th>Correlation ID</th></tr></thead>
          <tbody>{audit.map(a => <tr key={a.id}><td>{time(a.created_at)}</td><td>{a.actor}</td><td>{a.target_user_id}</td><td>{a.action}</td><td>{a.outcome}</td><td>{a.correlation_id}</td></tr>)}</tbody>
        </table></div>
        {!audit.length && <p className="empty">Chưa có sự kiện.</p>}
      </div>
      <div className="panel">
        <h2>Lịch sử phân quyền Engagement</h2>
        <div className="scroll"><table className="thtax-table"><thead><tr><th>Tài khoản</th><th>Client / Engagement</th><th>Role</th><th>Người cấp</th><th>Thời điểm cấp</th><th>Thu hồi</th></tr></thead>
          <tbody>{history.map(r => <tr key={r.id}><td>{r.user_id}</td><td>{names.get(r.client_id)||r.client_id} / {r.engagement_id}</td><td>{label(r.role)}</td><td>{r.granted_by}</td><td>{time(r.granted_at)}</td><td>{time(r.revoked_at)}</td></tr>)}</tbody>
        </table></div>
      </div>
    </>}
    {data && tab === "policy" && <div className="panel">
      <h2>Quyền từ Backend</h2>
      <p>Role Administrator không mặc nhiên có quyền đọc chứng từ. Các quyền nghiệp vụ phụ thuộc Client và Engagement được gán.</p>
      <div className="scroll"><table className="thtax-table"><thead><tr><th>Vai trò</th><th>Phạm vi</th><th>Permissions</th></tr></thead>
        <tbody>{Object.entries(data.system_role_permissions).map(([r,p]) => <tr key={r}><td>{label(r)}</td><td>Hệ thống</td><td>{p.join(", ")}</td></tr>)}
          {Object.entries(data.role_permissions).map(([r,p]) => <tr key={r}><td>{label(r)}</td><td>Client/Engagement</td><td>{p.join(", ")}</td></tr>)}</tbody>
      </table></div>
    </div>}
  </section>;
}
