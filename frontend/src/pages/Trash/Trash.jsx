import React, { useEffect, useState } from "react";
import { apiRequest } from "../../services/api";
import TablePagination from "../../components/TablePagination";
import { useConfirm } from "../../components/ConfirmationProvider";
import "../../styles/managerApproval.css";

function formatDate(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("vi-VN", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

export default function Trash({ me }) {
  const confirmAction = useConfirm();
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(50);
  const [refreshKey, setRefreshKey] = useState(0);
  const [busyId, setBusyId] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const isAdmin = me?.system_roles?.includes("administrator");

  useEffect(() => {
    let active = true;
    async function loadTrash() {
      setLoading(true);
      setError("");
      try {
        const result = await apiRequest(`/trash?limit=${limit}&offset=${offset}`);
        if (active) {
          setItems(result.items || []);
          setTotal(result.total || 0);
        }
      } catch (loadError) {
        if (active) setError(loadError.message || "Không tải được thùng rác.");
      } finally {
        if (active) setLoading(false);
      }
    }
    loadTrash();
    return () => { active = false; };
  }, [limit, offset, refreshKey]);

  async function restore(item) {
    const isAccount = item.item_type === "user_account";
    const displayName = isAccount ? item.user_id : item.file_name;
    const confirmed = await confirmAction({
      title: "Xác nhận khôi phục",
      message: isAccount
        ? `Khôi phục tài khoản ${item.user_id}?`
        : `Đưa tệp ${item.file_name} trở lại lịch sử upload?`,
      confirmText: "Khôi phục",
    });
    if (!confirmed) return;
    setBusyId(item.id);
    setError("");
    setNotice("");
    try {
      const path = isAccount
        ? `/trash/users/${encodeURIComponent(item.user_id)}/restore`
        : `/trash/submissions/${encodeURIComponent(item.id)}/restore`;
      await apiRequest(path, {
        method: "POST",
      });
      setNotice(`Đã khôi phục ${isAccount ? "tài khoản" : "tệp"} ${displayName}.`);
      setOffset(0);
      setRefreshKey((current) => current + 1);
    } catch (actionError) {
      setError(actionError.message || "Không thể khôi phục dữ liệu.");
    } finally {
      setBusyId("");
    }
  }

  async function permanentlyDelete(item) {
    const isAccount = item.item_type === "user_account";
    const displayName = isAccount ? item.user_id : item.file_name;
    const dataType = isAccount ? "tài khoản" : "tệp";
    const confirmed = await confirmAction({
      title: "Xác nhận xóa vĩnh viễn",
      message: `Xóa vĩnh viễn ${dataType} ${displayName}? Thao tác này không thể hoàn tác.`,
      confirmText: "Xóa vĩnh viễn",
    });
    if (!confirmed) return;
    setBusyId(item.id);
    setError("");
    setNotice("");
    try {
      const path = isAccount
        ? `/trash/users/${encodeURIComponent(item.user_id)}/permanent`
        : `/trash/submissions/${encodeURIComponent(item.id)}/permanent`;
      await apiRequest(path, {
        method: "DELETE",
      });
      setNotice(`Đã xóa vĩnh viễn ${isAccount ? "tài khoản" : "tệp"} ${displayName}.`);
      setOffset(0);
      setRefreshKey((current) => current + 1);
    } catch (actionError) {
      setError(actionError.message || "Không thể xóa vĩnh viễn dữ liệu.");
    } finally {
      setBusyId("");
    }
  }

  return (
    <section className="manager-approval">
      <div className="manager-approval-heading">
        <div>
          <h1>Thùng rác</h1>
        </div>
      </div>
      {error && <div className="notice error" role="alert">{error}</div>}
      {notice && <div className="notice success" role="status">{notice}</div>}
      <div className="panel">
        <h2>Dữ liệu đã xóa</h2>
        {loading ? <p className="empty" role="status">Đang tải thùng rác...</p> :
          items.length === 0 ? <p className="empty">Thùng rác hiện đang trống.</p> : (
            <div className="manager-approval-table-wrap">
              <table className="manager-approval-table ux-card-table" role="table">
                <thead role="rowgroup">
                  <tr role="row">
                    <th scope="col">Tệp / Tài khoản</th>
                    <th scope="col">Batch / Email</th>
                    <th scope="col">Lý do / Loại</th>
                    <th scope="col">Ngày xóa</th>
                    {isAdmin && <th scope="col">Người xóa</th>}
                    <th scope="col">Thao tác</th>
                  </tr>
                </thead>
                <tbody role="rowgroup">
                  {items.map((item) => (
                    <tr role="row" key={`${item.item_type}:${item.id}`}>
                      <td data-label="Tệp / Tài khoản">
                        {item.item_type === "user_account"
                          ? <><strong>{item.user_id}</strong><div>{item.display_name || "—"}</div></>
                          : item.file_name}
                      </td>
                      <td data-label="Batch / Email">
                        {item.item_type === "user_account" ? item.email || "—" : <code>{item.batch_id}</code>}
                      </td>
                      <td data-label="Lý do / Loại">
                        {item.item_type === "user_account" ? "Tài khoản" : item.reason || "—"}
                      </td>
                      <td data-label="Ngày xóa">{formatDate(item.deleted_at)}</td>
                      {isAdmin && <td data-label="Người xóa">{item.deleted_by}</td>}
                      <td data-label="Thao tác">
                        <div className="trash-actions">
                          <button type="button" className="secondary" disabled={Boolean(busyId)}
                            onClick={() => restore(item)}>
                            {busyId === item.id ? "Đang xử lý..." : "Khôi phục"}
                          </button>
                          {isAdmin && (
                            <button type="button" className="danger" disabled={Boolean(busyId)}
                              onClick={() => permanentlyDelete(item)}>
                              Xóa vĩnh viễn
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        {!loading && (
          <TablePagination
            total={total}
            offset={offset}
            limit={limit}
            onPageChange={setOffset}
            onPageSizeChange={(size) => { setLimit(size); setOffset(0); }}
          />
        )}
      </div>
    </section>
  );
}
