import React, { useEffect, useMemo, useState } from "react";
import {
  approveDocuments,
  getApprovalSummary,
  getManagerEngagementStatus,
  returnDocumentsToRequester,
} from "../../services/approvalService";
import "../../styles/managerApproval.css";

function messageOf(error) {
  return error?.message || "Không thể thực hiện thao tác.";
}

export default function ManagerApproval({ me }) {
  const engagements = useMemo(
    () => (me?.engagements || []).filter((item) => item.roles?.includes("engagement_manager")),
    [me]
  );
  const clients = useMemo(
    () => [...new Map(engagements.map((item) => [item.client_id, {
      id: item.client_id,
      name: item.client_name || item.client_id,
    }])).values()],
    [engagements]
  );
  const [clientId, setClientId] = useState("");
  const [engagementId, setEngagementId] = useState("");
  const [batchId, setBatchId] = useState("");
  const [batches, setBatches] = useState([]);
  const [summary, setSummary] = useState(null);
  const [selectedIds, setSelectedIds] = useState([]);
  const [approveNote, setApproveNote] = useState("");
  const [returnReason, setReturnReason] = useState("");
  const [loadingBatches, setLoadingBatches] = useState(false);
  const [loadingSummary, setLoadingSummary] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);

  const availableEngagements = engagements.filter((item) => item.client_id === clientId);
  const pending = summary?.pending || [];
  const exceptions = summary?.exceptions || [];

  useEffect(() => {
    if (!engagements.length) return;
    if (!engagements.some((item) => item.client_id === clientId && item.engagement_id === engagementId)) {
      setClientId(engagements[0].client_id);
      setEngagementId(engagements[0].engagement_id);
      setBatchId("");
    }
  }, [me]);

  useEffect(() => {
    let active = true;
    if (!clientId || !engagementId) {
      setBatches([]);
      return undefined;
    }
    setLoadingBatches(true);
    setError("");
    getManagerEngagementStatus(clientId, engagementId)
      .then((result) => {
        if (!active) return;
        setBatches(result.batches || []);
        setBatchId((current) => result.batches?.some((item) => item.batch_id === current)
          ? current : "");
      })
      .catch((err) => { if (active) setError(messageOf(err)); })
      .finally(() => { if (active) setLoadingBatches(false); });
    return () => { active = false; };
  }, [clientId, engagementId, revision]);

  useEffect(() => {
    let active = true;
    setSummary(null);
    setSelectedIds([]);
    if (!batchId) {
      setLoadingSummary(false);
      return undefined;
    }
    setLoadingSummary(true);
    setError("");
    getApprovalSummary(batchId)
      .then((result) => { if (active) setSummary(result); })
      .catch((err) => { if (active) setError(messageOf(err)); })
      .finally(() => { if (active) setLoadingSummary(false); });
    return () => { active = false; };
  }, [batchId, revision]);

  function toggleDocument(documentId, checked) {
    setSelectedIds((current) => checked
      ? [...new Set([...current, documentId])]
      : current.filter((id) => id !== documentId));
  }

  async function approveSelected() {
    if (!batchId || !selectedIds.length || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await approveDocuments(batchId, selectedIds, approveNote);
      setNotice(`Đã phê duyệt ${result.document_ids?.length || 0} chứng từ.` +
        (result.excluded?.length ? ` Có ${result.excluded.length} chứng từ không đủ điều kiện.` : ""));
      setSelectedIds([]);
      setRevision((value) => value + 1);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  }

  async function returnSelected() {
    if (!batchId || !selectedIds.length || !returnReason.trim() || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await returnDocumentsToRequester(batchId, selectedIds, returnReason);
      setNotice(`Đã trả ${result.document_ids?.length || 0} chứng từ về Requester kèm lý do.`);
      setSelectedIds([]);
      setReturnReason("");
      setRevision((value) => value + 1);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="manager-approval">
      <div className="manager-approval-heading">
        <div>
          <div className="eyebrow">ENGAGEMENT APPROVAL</div>
          <h1>Phê duyệt chứng từ</h1>
          <p className="muted">Chỉ hiển thị chứng từ Reviewer đã gửi Manager trong Engagement được phân công.</p>
        </div>
        <button className="secondary" type="button" disabled={busy || loadingSummary}
          onClick={() => setRevision((value) => value + 1)}>Làm mới</button>
      </div>

      <div className="panel manager-approval-filters">
        <label>Khách hàng
          <select value={clientId} onChange={(event) => {
            const next = event.target.value;
            const scope = engagements.find((item) => item.client_id === next);
            setClientId(next);
            setEngagementId(scope?.engagement_id || "");
            setBatchId("");
          }}>
            <option value="">Chọn khách hàng</option>
            {clients.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        <label>Engagement
          <select value={engagementId} onChange={(event) => {
            setEngagementId(event.target.value);
            setBatchId("");
          }}>
            <option value="">Chọn Engagement</option>
            {availableEngagements.map((item) => (
              <option key={item.engagement_id} value={item.engagement_id}>{item.engagement_id}</option>
            ))}
          </select>
        </label>
        <label>Batch
          <select value={batchId} disabled={!engagementId || loadingBatches}
            onChange={(event) => setBatchId(event.target.value)}>
            <option value="">{loadingBatches ? "Đang tải..." : "Chọn Batch"}</option>
            {batches.map((item) => (
              <option key={item.batch_id} value={item.batch_id}>
                {item.batch_id} · {item.total} chứng từ
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && <div className="notice error" role="alert">{error}</div>}
      {notice && <div className="notice success" role="status">{notice}</div>}
      {!engagements.length && <div className="panel">Tài khoản chưa được cấp quyền Engagement Manager.</div>}
      {loadingSummary && <p className="empty">Đang tải danh sách chờ phê duyệt...</p>}

      {summary && (
        <>
          <div className="manager-approval-counts">
            <div className="panel"><span>Tổng chứng từ</span><strong>{summary.counts?.total ?? 0}</strong></div>
            <div className="panel"><span>Chờ Manager</span><strong>{pending.length}</strong></div>
            <div className="panel"><span>Ngoại lệ</span><strong>{exceptions.length}</strong></div>
          </div>

          <div className="panel">
            <div className="section-heading">
              <div>
                <h2>Chờ phê duyệt</h2>
                <p className="muted">Chọn các chứng từ đã được Reviewer xác nhận.</p>
              </div>
              <span>{pending.length} chứng từ</span>
            </div>
            {!pending.length ? <p className="empty">Không có chứng từ chờ phê duyệt.</p> : (
              <div className="manager-approval-table-wrap">
                <table className="manager-approval-table">
                  <thead><tr>
                    <th>Chọn</th><th>Tên chứng từ</th><th>Reviewer</th><th>Số lần chỉnh sửa</th>
                    <th>Validation</th><th>Điều kiện</th>
                  </tr></thead>
                  <tbody>{pending.map((item) => (
                    <tr key={item.document_id}>
                      <td><input type="checkbox" checked={selectedIds.includes(item.document_id)}
                        disabled={busy} onChange={(event) => toggleDocument(item.document_id, event.target.checked)} /></td>
                      <td><strong>{item.file_name}</strong><small>{item.document_id}</small></td>
                      <td>{item.reviewed_by?.join(", ") || "—"}</td>
                      <td>{item.corrections}</td>
                      <td>
                        <span>{item.document_verdict || "—"}</span>
                        {!!item.blocking?.length && <small className="manager-error">Blocking: {item.blocking.join(", ")}</small>}
                        {!!item.warnings?.length && <small className="manager-warning">Cảnh báo: {item.warnings.join(", ")}</small>}
                      </td>
                      <td>{item.eligible
                        ? <span className="manager-eligible">Đủ điều kiện</span>
                        : <span className="manager-ineligible">{item.ineligible_reason || "Chưa đủ điều kiện"}</span>}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            )}
            <div className="manager-approval-actions">
              <label>Ghi chú phê duyệt (không bắt buộc)
                <textarea rows={2} maxLength={2000} value={approveNote}
                  onChange={(event) => setApproveNote(event.target.value)} disabled={busy} />
              </label>
              <button type="button" disabled={busy || !selectedIds.length}
                onClick={approveSelected}>Phê duyệt {selectedIds.length} chứng từ đã chọn</button>
              <label>Lý do từ chối / trả về Requester
                <textarea rows={2} maxLength={2000} value={returnReason}
                  onChange={(event) => setReturnReason(event.target.value)} disabled={busy} />
              </label>
              <button type="button" className="secondary"
                disabled={busy || !selectedIds.length || !returnReason.trim()}
                onClick={returnSelected}>Từ chối và trả về Requester</button>
            </div>
          </div>

          <div className="panel">
            <h2>Ngoại lệ</h2>
            {!exceptions.length ? <p className="empty">Không có hồ sơ ngoại lệ.</p> : (
              <div className="manager-approval-table-wrap">
                <table className="manager-approval-table">
                  <thead><tr><th>Tên chứng từ</th><th>Trạng thái</th><th>Lý do</th></tr></thead>
                  <tbody>{exceptions.map((item) => (
                    <tr key={item.document_id}>
                      <td>{item.file_name}</td><td>{item.review_status || item.review_queue || "—"}</td><td>{item.reason}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}
