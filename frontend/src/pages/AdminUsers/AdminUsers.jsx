import React, { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { apiRequest } from "../../services/api";
import { listClients } from "../../services/clientService";
import TablePagination, { useTablePagination } from "../../components/TablePagination";
import { roleLabels } from "../../auth/permissions";
import { useConfirm } from "../../components/ConfirmationProvider";
import ExpandableText from "../../components/ExpandableText";
import "../../styles/adminUsers.css";

const empty = { user_id: "", display_name: "", email: "", password: "" };
const label = (role) => roleLabels[role] || role;
const time = (value) => value ? new Date(value).toLocaleString("vi-VN") : "—";
const temporarilyLocked = (user) => Boolean(user?.locked_until && Date.parse(user.locked_until) > Date.now());
const needsUnlock = (user) => !user.is_active || temporarilyLocked(user);
const accountStatus = (user) => !user.is_active ? "Đã khóa" : temporarilyLocked(user) ? "Khóa tạm đến " + time(user.locked_until) : "Đang hoạt động";

function Scope({ value, onChange, clients }) {
  const engagements = clients.find(c => c.id === value.client_id)?.engagements || [];
  return <>
    <label><span>Khách hàng<span className="required-marker"> (*)</span></span>
      <select value={value.client_id} required onChange={e => onChange({ ...value, client_id: e.target.value, engagement_id: "" })}>
        <option value="">Chọn khách hàng</option>
        {clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
      </select>
    </label>
    <label><span>Engagement<span className="required-marker"> (*)</span></span>
      <select value={value.engagement_id} required onChange={e => onChange({ ...value, engagement_id: e.target.value })}>
        <option value="">Chọn Engagement</option>
        {engagements.map(e => <option key={e.engagement_id} value={e.engagement_id}>{e.engagement_id}</option>)}
      </select>
    </label>
  </>;
}

export default function AdminUsers({ me }) {
  const confirmAction = useConfirm();
  const [searchParams] = useSearchParams();
  const [data, setData] = useState(null);
  const [clients, setClients] = useState([]);
  const [audit, setAudit] = useState([]);
  const [auditTotal, setAuditTotal] = useState(0);
  const [auditOffset, setAuditOffset] = useState(0);
  const [auditLimit, setAuditLimit] = useState(50);
  const [history, setHistory] = useState([]);
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(50);
  const [form, setForm] = useState(empty);
  const [createScope, setCreateScope] = useState({ client_id: "", engagement_id: "" });
  const [createRole, setCreateRole] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [editName, setEditName] = useState("");
  const [editEmail, setEditEmail] = useState("");
  const [grant, setGrant] = useState({ client_id: "", engagement_id: "", role: "requester" });
  const [roleDrafts, setRoleDrafts] = useState({});
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const requestedAccountId = searchParams.get("account_id");

  useEffect(() => {
    if (!requestedAccountId || loading) return;
    const timer = window.setTimeout(() => {
      const row = document.querySelector(`[data-account-id="${CSS.escape(requestedAccountId)}"]`);
      if (!row) return;
      row.scrollIntoView({ behavior: "smooth", block: "center" });
      row.classList.add("ai-target-row");
      window.setTimeout(() => row.classList.remove("ai-target-row"), 3000);
    }, 50);
    return () => window.clearTimeout(timer);
  }, [requestedAccountId, loading]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [tab, setTab] = useState("users");
  const canManage = (me?.system_permissions || []).includes("user.manage");
  const selected = data?.items.find(u => u.user_id === selectedId);
  const [, setStatusTick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setStatusTick(v => v + 1), 15000);
    return () => clearInterval(timer);
  }, []);
  const selectedGrant = selected?.engagement_roles.find(
    r => r.client_id === grant.client_id && r.engagement_id === grant.engagement_id
  );
  const names = new Map(clients.map(c => [c.id, c.name]));
  const historyPager = useTablePagination(history, history.length);
  const selectedRolePager = useTablePagination(selected?.engagement_roles || [], selectedId);

  useEffect(() => {
    if (!selectedId) return undefined;
    const closeOnEscape = event => {
      if (event.key === "Escape" && !busy) setSelectedId("");
    };
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [selectedId, busy]);

  async function load(page = offset, pageSize = limit, auditPage = auditOffset, auditPageSize = auditLimit) {
    setLoading(true);
    try {
      const [users, cs, events, grants] = await Promise.all([
        apiRequest(`/admin/users?limit=${pageSize}&offset=${page}`), listClients(),
        apiRequest(`/admin/system-audit?limit=${auditPageSize}&offset=${auditPage}&include_total=true`),
        apiRequest("/admin/engagement-roles?include_revoked=true"),
      ]);
      setData(users); setClients(cs); setAudit(events.items); setAuditTotal(events.total); setAuditOffset(auditPage);
      setAuditLimit(auditPageSize); setHistory(grants); setOffset(page);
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
    setEditEmail(u.email || "");
    setGrant({ client_id: "", engagement_id: "", role: "requester" });
    setRoleDrafts(Object.fromEntries(u.engagement_roles.map(r => [r.id, r.role])));
  }
  async function create(event) {
    event.preventDefault();
    if (busy) return;
    const payload = {
      user_id: form.user_id.trim().toLowerCase(),
      display_name: form.display_name.trim() || null,
      email: form.email.trim() || null,
      client_id: createScope.client_id,
      engagement_id: createScope.engagement_id,
      role: createRole,
    };
    if (data.auth_mode === "password") payload.password = form.password;
    const confirmed = await confirmAction({
      title: "Xác nhận tạo tài khoản",
      message: `Tạo tài khoản ${payload.user_id} với vai trò ${label(createRole)} trong Engagement ${createScope.engagement_id}?`,
      confirmText: "Tạo tài khoản",
    });
    if (!confirmed) return;
    // Clear the password immediately; never display it in status or localStorage.
    setForm(f => ({ ...f, password: "" }));
    await mutate(async () => {
      await apiRequest("/admin/users", { method: "POST", body: JSON.stringify(payload) });
      setForm(empty);
      setCreateRole("");
      setCreateScope({ client_id: "", engagement_id: "" });
    }, "Đã tạo tài khoản và cấp vai trò.");
  }
  async function saveProfile(event) {
    event.preventDefault();
    if (busy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận cập nhật tài khoản",
      message: `Lưu thay đổi hồ sơ của tài khoản ${selectedId}?`,
      confirmText: "Lưu thay đổi",
    });
    if (!confirmed) return;
    await mutate(() => apiRequest(`/admin/users/${encodeURIComponent(selectedId)}`, {
      method: "PATCH", body: JSON.stringify({
        display_name: editName.trim() || null,
        email: editEmail.trim() || null,
      }),
    }), "Đã cập nhật hồ sơ.");
  }
  async function changeStatus() {
    if (busy) return;
    const unlock = needsUnlock(selected);
    const confirmed = await confirmAction({
      title: `Xác nhận ${!unlock ? "khóa" : "mở khóa"} tài khoản`,
      message: `${!unlock ? "Khóa" : "Mở khóa"} tài khoản ${selected.user_id}? Các token cũ sẽ không dùng lại được.`,
      confirmText: !unlock ? "Khóa tài khoản" : "Mở khóa",
    });
    if (!confirmed) return;
    await mutate(() => apiRequest(`/admin/users/${encodeURIComponent(selectedId)}/status`, {
      method: "PATCH", body: JSON.stringify({ is_active: unlock }),
    }), "Đã cập nhật trạng thái.");
  }
  async function deleteAccount() {
    if (busy) return;
    const confirmed = await confirmAction({
      title: "Chuyển tài khoản vào thùng rác",
      message: `Xóa tài khoản ${selectedId}? Có thể khôi phục từ thùng rác.`,
      confirmText: "Xóa tài khoản",
    });
    if (!confirmed) return;
    await mutate(async () => {
      await apiRequest(`/admin/users/${encodeURIComponent(selectedId)}`, { method: "DELETE" });
      setSelectedId("");
    }, "Đã chuyển tài khoản vào thùng rác.");
  }
  async function giveRole(event) {
    event.preventDefault();
    if (busy) return;
    const existing = selected?.engagement_roles.find(
      r => r.client_id === grant.client_id && r.engagement_id === grant.engagement_id
    );
    const confirmed = await confirmAction({
      title: existing ? "Xác nhận cập nhật vai trò" : "Xác nhận cấp vai trò",
      message: existing
        ? `Đổi vai trò của ${selectedId} trong ${grant.engagement_id} từ ${label(existing.role)} thành ${label(grant.role)}?`
        : `Cấp vai trò ${label(grant.role)} cho ${selectedId} trong Engagement ${grant.engagement_id}?`,
      confirmText: existing ? "Cập nhật vai trò" : "Cấp vai trò",
    });
    if (!confirmed) return;
    await mutate(() => existing
      ? apiRequest(`/admin/engagement-roles/${existing.id}`, {
        method: "PATCH", body: JSON.stringify({ role: grant.role }),
      })
      : apiRequest("/admin/engagement-roles", {
        method: "POST", body: JSON.stringify({
          user_id: selectedId, client_id: grant.client_id, engagement_id: grant.engagement_id, role: grant.role,
        }),
      }), existing ? "Đã cập nhật vai trò." : "Đã cấp vai trò.");
  }
  async function revoke(item) {
    if (busy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận thu hồi vai trò",
      message: `Thu hồi ${label(item.role)} trong ${item.engagement_id}?`,
      confirmText: "Thu hồi",
    });
    if (!confirmed) return;
    await mutate(() => apiRequest(`/admin/engagement-roles/${item.id}`, { method: "DELETE" }), "Đã thu hồi vai trò.");
  }
  async function updateRole(item) {
    const nextRole = roleDrafts[item.id] || item.role;
    if (busy || nextRole === item.role) return;
    const confirmed = await confirmAction({
      title: "Xác nhận thay đổi vai trò",
      message: `Đổi vai trò của ${selectedId} trong ${item.engagement_id} từ ${label(item.role)} thành ${label(nextRole)}?`,
      confirmText: "Cập nhật vai trò",
    });
    if (!confirmed) return;
    await mutate(() => apiRequest(`/admin/engagement-roles/${item.id}`, {
      method: "PATCH",
      body: JSON.stringify({ role: nextRole }),
    }), "Đã cập nhật vai trò.");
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
        <p className="muted">{data.auth_mode === "oidc" ? "Đăng ký định danh THTAX đã được tạo tại Keycloak. Mật khẩu và MFA do Keycloak quản lý." : "Mật khẩu ban đầu là mật khẩu tạm thời; người dùng phải đổi khi đăng nhập lần đầu."}</p>
        <form onSubmit={create} className="g107-form">
          <label><span>Tên đăng nhập<span className="required-marker"> (*)</span></span><input value={form.user_id} maxLength={128} required autoComplete="off" onChange={e => setForm({ ...form, user_id: e.target.value.toLowerCase() })}/></label>
          <label>Tên hiển thị<input value={form.display_name} maxLength={255} onChange={e => setForm({ ...form, display_name: e.target.value })}/></label>
          <label><span>Email nhân viên<span className="required-marker"> (*)</span></span><input type="email" maxLength={320} required value={form.email} onChange={e => setForm({ ...form, email: e.target.value })}/></label>
          {data.auth_mode === "password" && <label><span>Mật khẩu ban đầu<span className="required-marker"> (*)</span></span><input type="password" autoComplete="new-password" minLength={12} maxLength={128} required value={form.password} onChange={e => setForm({ ...form, password: e.target.value })}/></label>}
          <h3 className="g107-initial-role-heading">Vai trò ban đầu</h3>
          <Scope value={createScope} onChange={setCreateScope} clients={clients}/>
          <label><span>Vai trò<span className="required-marker"> (*)</span></span><select value={createRole} required onChange={e => setCreateRole(e.target.value)}>
            <option value="">Chọn vai trò</option>
            <option value="requester">Requester</option>
            <option value="reviewer">Reviewer</option>
            <option value="engagement_manager">Engagement Manager</option>
          </select></label>

          <button type="submit" disabled={busy || loading || !createRole || !createScope.client_id || !createScope.engagement_id}>Tạo tài khoản</button>
        </form>
      </div>
      <div className="panel">
        <h2>Danh sách tài khoản ({data.total})</h2>
        <div className="scroll"><table className="thtax-table">
          <thead><tr><th>Tên đăng nhập</th><th>Tên hiển thị</th><th>Email</th><th>Role</th><th>Trạng thái</th><th>Quản lý</th></tr></thead>
          <tbody>{data.items.map(u => <tr key={u.user_id} data-account-id={u.user_id}>
            <td><strong><ExpandableText>{u.user_id}</ExpandableText></strong>{u.user_id === me.user_id && <div className="muted">Bạn</div>}</td>
            <td><ExpandableText>{u.display_name || "—"}</ExpandableText></td>
            <td><ExpandableText>{u.email || "—"}</ExpandableText></td>
            <td><ExpandableText>{[...new Set([...u.system_roles, ...u.engagement_roles.map(r => r.role)])].map(label).join(", ") || "Chưa cấp"}</ExpandableText></td>
            <td>{accountStatus(u)}</td>
            <td><button className="secondary" type="button" disabled={busy || loading} onClick={() => choose(u)}>Chi tiết</button></td>
          </tr>)}</tbody>
        </table></div>
        {!data.items.length && <p className="empty">Chưa có tài khoản.</p>}
        <TablePagination total={data.total} offset={offset} limit={limit} disabled={busy || loading}
          onPageChange={(nextOffset) => load(nextOffset)}
          onPageSizeChange={(nextLimit) => { setLimit(nextLimit); load(0, nextLimit); }} />
      </div>
      {selected && <div className="g107-detail-backdrop" onMouseDown={event => {
        if (event.target === event.currentTarget && !busy) setSelectedId("");
      }}>
        <section className="g107-detail-modal" role="dialog" aria-modal="true" aria-labelledby="g107-detail-title">
        <header className="g107-detail-header">
          <div>
            <h2 id="g107-detail-title">Chi tiết tài khoản</h2>
            <p className="muted">{selected.user_id} · {accountStatus(selected)}</p>
          </div>
          <button className="secondary" type="button" disabled={busy} onClick={() => setSelectedId("")}>Đóng</button>
        </header>
        {error && <div className="notice error" role="alert">{error}</div>}
        {notice && <div className="notice success" role="status">{notice}</div>}
        <h3>Thông tin tài khoản</h3>
        <form className="g107-form" onSubmit={saveProfile}>
          <label><span>Tên hiển thị</span><input maxLength={255} value={editName} onChange={e => setEditName(e.target.value)}/></label>
          <label><span>Email nhân viên</span><input type="email" maxLength={320} value={editEmail} onChange={e => setEditEmail(e.target.value)}/></label>
          <button type="submit" disabled={busy || loading}>Lưu thông tin</button>
          <button className="secondary" type="button" disabled={busy || loading || selectedId === me.user_id || (!needsUnlock(selected) && selected.system_roles.includes("administrator"))} onClick={changeStatus}>{needsUnlock(selected) ? "Mở khóa tài khoản" : "Khóa tài khoản"}</button>
          <button className="danger" type="button" disabled={busy || loading || selectedId === me.user_id || selected.system_roles.length > 0} onClick={deleteAccount}>Xóa tài khoản</button>
        </form>
        <h3>Vai trò cấp hệ thống</h3>
        <p>{selected.system_roles.map(label).join(", ") || "Không có"}</p>
        <p className="muted">{selected.system_permissions.join(", ") || "—"}</p>
        <h3>Vai trò theo Engagement</h3>
        <div className="scroll"><table className="thtax-table">
          <thead><tr><th>Khách hàng</th><th>Engagement</th><th>Vai trò</th><th>Quyền</th><th></th></tr></thead>
          <tbody>{selectedRolePager.items.map(r => <tr key={r.id}>
            <td><ExpandableText>{names.get(r.client_id) || r.client_id}</ExpandableText></td>
            <td><ExpandableText>{r.engagement_id}</ExpandableText></td>
            <td><div className="g107-role-edit">
              <select aria-label={`Vai trò của ${selectedId} trong ${r.engagement_id}`}
                value={roleDrafts[r.id] || r.role} disabled={busy || loading || selectedId === me.user_id}
                onChange={e => setRoleDrafts(current => ({ ...current, [r.id]: e.target.value }))}>
                <option value="requester">Requester</option>
                <option value="reviewer">Reviewer</option>
                <option value="engagement_manager">Engagement Manager</option>
              </select>
              <button className="secondary" type="button" disabled={busy || loading || selectedId === me.user_id || (roleDrafts[r.id] || r.role) === r.role}
                onClick={() => updateRole(r)}>Lưu vai trò</button>
            </div></td>
            <td><ExpandableText>{r.permissions.join(", ")}</ExpandableText></td>
            <td><button className="secondary" type="button" disabled={busy || loading} onClick={() => revoke(r)}>Thu hồi</button></td>
          </tr>)}</tbody>
        </table></div>
        {!selected.engagement_roles.length && <p className="empty">Chưa có quyền nghiệp vụ.</p>}
        <TablePagination total={selectedRolePager.total} offset={selectedRolePager.offset} limit={selectedRolePager.limit}
          onPageChange={selectedRolePager.setOffset} onPageSizeChange={selectedRolePager.setLimit}
          disabled={busy || loading} />
        {selected.is_active && !temporarilyLocked(selected) && selectedId !== me.user_id && <>
          <h3>Cấp hoặc sửa vai trò</h3>
          <form className="g107-form" onSubmit={giveRole}>
          <Scope value={grant} onChange={next => setGrant(current => {
            const existing = selected.engagement_roles.find(
              r => r.client_id === next.client_id && r.engagement_id === next.engagement_id
            );
            return { ...next, role: existing?.role || current.role };
          })} clients={clients}/>
          <label><span>Vai trò<span className="required-marker"> (*)</span></span><select value={grant.role} required onChange={e => setGrant({ ...grant, role: e.target.value })}>
            <option value="requester">Requester</option><option value="reviewer">Reviewer</option><option value="engagement_manager">Engagement Manager</option>
          </select></label>
          <button type="submit" disabled={busy || loading || !grant.client_id || !grant.engagement_id || (selectedGrant && selectedGrant.role === grant.role)}>
            {selectedGrant ? "Cập nhật vai trò" : "Cấp vai trò"}
          </button>
          </form>
        </>}
        </section>
      </div>}
    </>}
    {data && tab === "audit" && <>
      <div className="panel">
        <h2>Nhật ký quản trị hệ thống</h2>
        <div className="scroll"><table className="thtax-table"><thead><tr><th>Thời gian</th><th>Actor</th><th>Tài khoản</th><th>Hành động</th><th>Kết quả</th><th>Correlation ID</th></tr></thead>
          <tbody>{audit.map(a => <tr key={a.id}><td>{time(a.created_at)}</td><td><ExpandableText>{a.actor}</ExpandableText></td><td><ExpandableText>{a.target_user_id}</ExpandableText></td><td><ExpandableText>{a.action}</ExpandableText></td><td>{a.outcome}</td><td><ExpandableText>{a.correlation_id}</ExpandableText></td></tr>)}</tbody>
        </table></div>
        {!audit.length && <p className="empty">Chưa có sự kiện.</p>}
        <TablePagination total={auditTotal} offset={auditOffset} limit={auditLimit} disabled={loading}
          onPageChange={(nextOffset) => load(offset, limit, nextOffset)}
          onPageSizeChange={(nextLimit) => load(offset, limit, 0, nextLimit)} />
      </div>
      <div className="panel">
        <h2>Lịch sử phân quyền Engagement</h2>
        <div className="scroll"><table className="thtax-table"><thead><tr><th>Tài khoản</th><th>Client / Engagement</th><th>Role</th><th>Người cấp</th><th>Thời điểm cấp</th><th>Thu hồi</th></tr></thead>
          <tbody>{historyPager.items.map(r => <tr key={r.id}><td><ExpandableText>{r.user_id}</ExpandableText></td><td><ExpandableText>{names.get(r.client_id)||r.client_id} / {r.engagement_id}</ExpandableText></td><td>{label(r.role)}</td><td><ExpandableText>{r.granted_by}</ExpandableText></td><td>{time(r.granted_at)}</td><td>{time(r.revoked_at)}</td></tr>)}</tbody>
        </table></div>
        <TablePagination total={historyPager.total} offset={historyPager.offset} limit={historyPager.limit}
          onPageChange={historyPager.setOffset} onPageSizeChange={historyPager.setLimit} disabled={loading} />
      </div>
    </>}
    {data && tab === "policy" && <div className="panel">
      <h2>Chính sách phân quyền</h2>
      <p>Role Administrator không mặc nhiên có quyền đọc chứng từ. Các quyền nghiệp vụ phụ thuộc Client và Engagement được gán.</p>
      <div className="scroll"><table className="thtax-table"><thead><tr><th>Vai trò</th><th>Phạm vi</th><th>Permissions</th></tr></thead>
        <tbody>{Object.entries(data.system_role_permissions).map(([r,p]) => <tr key={r}><td>{label(r)}</td><td>Hệ thống</td><td>{p.join(", ")}</td></tr>)}
          {Object.entries(data.role_permissions).map(([r,p]) => <tr key={r}><td>{label(r)}</td><td>Client/Engagement</td><td>{p.join(", ")}</td></tr>)}</tbody>
      </table></div>
    </div>}
  </section>;
}
