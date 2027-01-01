import React, { useEffect, useMemo, useState } from "react";
import SearchForm from "../../components/SearchForm";
import { matchesSearch } from "../../components/search.js";
import TablePagination, { useTablePagination } from "../../components/TablePagination";
import { useConfirm } from "../../components/ConfirmationProvider";
import ExpandableText from "../../components/ExpandableText";
import { apiRequest } from "../../services/api";
import { listClients } from "../../services/clientService";
import { getManagerEngagementStatus } from "../../services/approvalService";

export default function Engagements({ me }) {
  const confirmAction = useConfirm();
  const [clients, setClients] = useState([]);
  const [search, setSearch] = useState("");
  const [grants, setGrants] = useState([]);
  const [users, setUsers] = useState([]);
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
      let userRows = [];
      if (canGrant) {
        const [grantResponse, userResponse] = await Promise.all([
          apiRequest("/admin/engagement-roles?include_revoked=false"),
          apiRequest("/admin/users?limit=200&offset=0"),
        ]);
        roleRows = grantResponse;
        userRows = userResponse.items || [];
      }
      setClients(rows || []);
      setBatchCounts(Object.fromEntries(counts));
      setGrants(roleRows);
      setUsers(userRows);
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
  const visibleEngagements = engagementOptions.filter(item => matchesSearch(search, item.client_name, item.client_id, item.engagement_id));
  const engagementPager = useTablePagination(visibleEngagements, search);
  const grantsPager = useTablePagination(grants, grants.length);
  const grantEngagements = engagementOptions.filter((item) => item.client_id === grantClientId);
  const names = new Map(clients.map((client) => [client.id, client.name]));

  async function createEngagement(event) {
    event.preventDefault();
    if (!clientId || !engagementCode.trim() || busy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận tạo Engagement",
      message: `Tạo Engagement ${engagementCode.trim()} cho khách hàng đã chọn?`,
      confirmText: "Tạo Engagement",
    });
    if (!confirmed) return;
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
    if (!grantClientId || !grantEngagementId || !userId || busy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận phân công",
      message: `Cấp vai trò ${role} cho ${userId} trong Engagement ${grantEngagementId}?`,
      confirmText: "Phân công",
    });
    if (!confirmed) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await apiRequest("/admin/engagement-roles", {
        method: "POST",
        body: JSON.stringify({
          user_id: userId, client_id: grantClientId,
          engagement_id: grantEngagementId, role,
        }),
      });
      setNotice(`Đã cấp vai trò ${role} cho ${userId}.`);
      setUserId("");
      await load();
    } catch (err) { setError(err.message || "Không thể cấp vai trò."); }
    finally { setBusy(false); }
  }

  async function revokeRole(grant) {
    if (busy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận thu hồi vai trò",
      message: `Thu hồi vai trò ${grant.role} của ${grant.user_id}?`,
      confirmText: "Thu hồi",
    });
    if (!confirmed) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await apiRequest(`/admin/engagement-roles/${grant.id}`, { method: "DELETE" });
      setNotice("Đã thu hồi vai trò; lịch sử phân quyền được giữ lại.");
      await load();
    } catch (err) { setError(err.message || "Không thể thu hồi vai trò."); }
    finally { setBusy(false); }
  }

  return <section>
    <div className="enterprise-heading"><div>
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
          <label><span>Khách hàng<span className="required-marker"> (*)</span></span><select value={clientId} onChange={(event) => setClientId(event.target.value)} required>
            <option value="">Chọn khách hàng</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.name} · {client.tax_id}</option>)}
          </select></label>
          <label><span>Mã Engagement<span className="required-marker"> (*)</span></span><input value={engagementCode} onChange={(event) => setEngagementCode(event.target.value)}
            maxLength={64} placeholder="VD: ENG-2026-001" required /></label>
          <button type="submit" disabled={busy || !clientId || !engagementCode.trim()}>Tạo Engagement</button>
        </form>
      </div>}
        <TablePagination total={engagementPager.total} offset={engagementPager.offset} limit={engagementPager.limit}
      onPageChange={engagementPager.setOffset} onPageSizeChange={engagementPager.setLimit} />
      <div className="panel">
        <h2>{canManage ? "Danh sách Engagement" : "Engagement được phân công"}</h2>
        <SearchForm value={search} onSearch={setSearch} disabled={loading || busy} label="Tìm Engagement" placeholder="Tên khách hàng, mã Engagement…" />
        {!engagementPager.total ? <p className="empty">Không có Engagement phù hợp.</p> :
          <div className="manager-approval-table-wrap"><table className="manager-approval-table ux-card-table" role="table">
            <thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Khách hàng</th><th role="columnheader" scope="col">Client ID</th><th role="columnheader" scope="col">Engagement ID</th><th role="columnheader" scope="col">Vai trò</th><th role="columnheader" scope="col">Batch</th><th role="columnheader" scope="col">Chứng từ</th></tr></thead>
            <tbody role="rowgroup">{engagementPager.items.map((item) => {
              const scope = (me?.engagements || []).find((entry) => entry.client_id === item.client_id && entry.engagement_id === item.engagement_id);
              const data = batchCounts[`${item.client_id}:${item.engagement_id}`];
              return <tr role="row" key={`${item.client_id}:${item.engagement_id}`}>
                <td role="cell" data-label="Khách hàng"><ExpandableText>{item.client_name}</ExpandableText></td><td role="cell" data-label="Client ID"><ExpandableText>{item.client_id}</ExpandableText></td><td role="cell" data-label="Engagement ID"><strong><ExpandableText>{item.engagement_id}</ExpandableText></strong></td>
                <td role="cell" data-label="Vai trò"><ExpandableText>{canManage ? (scope?.roles || []).join(", ") || "Quản trị" : (scope?.roles || []).join(", ") || "—"}</ExpandableText></td>
                <td role="cell" data-label="Batch">{data?.batches?.length ?? "—"}</td><td role="cell" data-label="Chứng từ">{data?.total ?? "—"}</td>
              </tr>;
            })}</tbody></table></div>}
      </div>
      {canGrant && <div className="panel">
        <h2>Phân công trong Engagement</h2>
        <form className="manager-approval-filters" onSubmit={grantRole}>
          <label><span>Khách hàng<span className="required-marker"> (*)</span></span><select value={grantClientId} onChange={(event) => {
            const next = event.target.value; setGrantClientId(next);
            setGrantEngagementId(engagementOptions.find((item) => item.client_id === next)?.engagement_id || "");
          }} required><option value="">Chọn khách hàng</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.name}</option>)}</select></label>
          <label><span>Engagement<span className="required-marker"> (*)</span></span><select value={grantEngagementId} onChange={(event) => setGrantEngagementId(event.target.value)} required>
            <option value="">Chọn Engagement</option>{grantEngagements.map((item) => <option key={item.engagement_id} value={item.engagement_id}>{item.engagement_id}</option>)}
          </select></label>
          <label><span>User<span className="required-marker"> (*)</span></span><select value={userId} onChange={(event) => setUserId(event.target.value)} required>
            <option value="">Chọn tài khoản</option>
            {users.filter((item) => item.is_active).map((item) => (
              <option key={item.user_id} value={item.user_id}>
                {item.display_name || item.user_id} — {item.user_id}
              </option>
            ))}
          </select></label>
          <label><span>Vai trò<span className="required-marker"> (*)</span></span><select value={role} onChange={(event) => setRole(event.target.value)} required>
            <option value="requester">Requester</option>
            <option value="reviewer">Reviewer</option>
            <option value="engagement_manager">Engagement Manager</option>
          </select></label>
          <button type="submit" disabled={busy || !grantEngagementId || !userId}>Phân công</button>
        </form>
        <h3>Vai trò đang hiệu lực</h3>
        {!grants.length ? <p className="empty">Chưa có phân quyền Engagement.</p> :
          <div className="manager-approval-table-wrap"><table className="manager-approval-table ux-card-table" role="table">
            <thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">User ID</th><th role="columnheader" scope="col">Khách hàng</th><th role="columnheader" scope="col">Engagement</th><th role="columnheader" scope="col">Vai trò</th><th role="columnheader" scope="col">Người cấp</th><th role="columnheader" scope="col"></th></tr></thead>
            <tbody role="rowgroup">{grantsPager.items.map((grant) => <tr role="row" key={grant.id}><td role="cell" data-label="User ID"><ExpandableText>{grant.user_id}</ExpandableText></td>
              <td role="cell" data-label="Khách hàng"><ExpandableText>{names.get(grant.client_id) || grant.client_id}</ExpandableText></td><td role="cell" data-label="Engagement"><ExpandableText>{grant.engagement_id}</ExpandableText></td><td role="cell" data-label="Vai trò">{grant.role}</td><td role="cell" data-label="Người cấp"><ExpandableText>{grant.granted_by}</ExpandableText></td>
              <td role="cell" data-label="Thao tác"><button className="secondary" type="button" disabled={busy} onClick={() => revokeRole(grant)}>Thu hồi</button></td>
            </tr>)}</tbody></table></div>}
        <TablePagination total={grantsPager.total} offset={grantsPager.offset} limit={grantsPager.limit}
          onPageChange={grantsPager.setOffset} onPageSizeChange={grantsPager.setLimit} />
      </div>}
    </>}
  </section>;
}
