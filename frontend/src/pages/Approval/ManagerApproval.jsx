import React, { useEffect, useMemo, useState } from "react";
import SearchForm from "../../components/SearchForm";
import { matchesSearch } from "../../components/search.js";
import {
  approveDocuments, getApprovalSummary, getManagerEngagementStatus, rejectDocuments, reprocessDocument,
  retryJob, returnDocumentsToRequester,
} from "../../services/approvalService";
import { getDocumentReview } from "../../services/reviewService";
import { IdentityCollisions, OriginalPreview } from "../Review/ReviewDetail";
import { ADMIN_NOTICE, changeLabel, formatTime, isAdminIntervention, isNote, reasonLabel, reviewStatusLabel }
  from "../Review/workflowLabels";
import { buildApproval, canApprove, describeExcluded } from "./approvalRequest";
import "../../styles/managerApproval.css";

function messageOf(error) {
  return error?.message || "Không thể thực hiện thao tác.";
}

function ManagerDocumentDetail({ document, onClose }) {
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    const controller = new AbortController();

    getDocumentReview(document.document_id, controller.signal)
      .then((result) => {
        if (active) setDetail(result);
      })
      .catch((err) => {
        if (active && err.name !== "AbortError") setError(messageOf(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [document.document_id]);
  return (
    <div className="manager-detail-backdrop" role="presentation" onMouseDown={(event) => {
      if (event.target === event.currentTarget) onClose();
    }}>
      <section className="manager-detail panel" role="dialog" aria-modal="true" aria-label="Chi tiết chứng từ">
        <header className="manager-detail-header">
          <div><h2>{document.file_name}</h2><small>{document.document_id}</small></div>
          <button className="secondary" type="button" onClick={onClose}>Đóng</button>
        </header>
        {error && <div className="notice error" role="alert">{error}</div>}
        {loading ? <p className="empty">Đang tải bằng chứng gốc và kết quả kiểm duyệt...</p> : detail && (
          <>
            <p className="muted">Manager xem xét kết quả đã được Reviewer xác nhận. Phê duyệt không chạy lại OCR.</p>
            {document.data_version && detail.data_version !== document.data_version &&
              <div className="notice error" role="alert">Dữ liệu đã đổi so với danh sách chờ duyệt. Hãy đóng và bấm Làm mới trước khi quyết định.</div>}
            {detail.submitted_version && detail.submitted_version !== detail.data_version &&
              <div className="notice error" role="alert">Dữ liệu đã đổi sau khi Reviewer gửi. Không thể phê duyệt phiên bản này; hãy trả về Reviewer.</div>}
            <IdentityCollisions items={detail.identity_collisions} />
            <p className="muted">Phiên bản dữ liệu: <code title={detail.data_version || ""}>{detail.data_version?.slice(0, 12) || "—"}</code></p>
            <div className="manager-detail-grid">
              <section>
                <OriginalPreview document={document} />
              </section>
              <section>
                <h3>Đối chiếu dữ liệu trích xuất và Reviewer</h3>
                <div className="manager-detail-table-wrap">
                  <table className="manager-detail-table ux-card-table" role="table">
                    <thead role="rowgroup">
                      <tr role="row">
                        <th scope="col">Trường</th>
                        <th scope="col">OCR gốc</th>
                        <th scope="col">Giá trị ban đầu</th>
                        <th scope="col">Reviewer chỉnh sửa</th>
                        <th scope="col">Giá trị hiệu lực</th>
                        <th scope="col">Nguồn</th>
                      </tr>
                    </thead>
                    <tbody role="rowgroup">
                      {(detail.fields || []).filter((field) => field.field_name !== "page_text").map((field) => (
                        <tr role="row" key={field.id}>
                          <td data-label="Trường"><code>{field.field_name}</code></td>
                          <td data-label="OCR gốc">{field.raw_value ?? "—"}</td>
                          <td data-label="Giá trị ban đầu">{field.original_value ?? "—"}</td>
                          <td data-label="Reviewer chỉnh sửa">
                            {field.corrected_value ?? "Chưa chỉnh sửa"}
                          </td>
                          <td data-label="Giá trị hiệu lực">
                            <strong>{field.effective_value ?? "—"}</strong>
                          </td>
                          <td data-label="Nguồn">
                            {field.extraction_method || "—"}
                            {field.confidence != null
                              ? ` · ${Math.round(field.confidence * 100)}%`
                              : ""}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            </div>
            <section className="manager-detail-section">
              <h3>Validation</h3>
              {!(detail.validations || []).length ? <p className="empty">Không có bản ghi validation.</p> : (
                <ul>{detail.validations.map((item) => <li key={item.id}>
                  <strong>{item.rule_code}</strong> · {item.status} · {item.message || "—"}
                </li>)}</ul>
              )}
              <p>Blocking: {(detail.blocking || []).join(", ") || "Không có"} · Cảnh báo: {(detail.warnings || []).join(", ") || "Không có"}</p>
            </section>
            <section className="manager-detail-section">
              <h3>Lịch sử chỉnh sửa của Reviewer</h3>
              {!(detail.changes || []).length ? <p className="empty">Không có chỉnh sửa; dữ liệu đang dùng là kết quả trích xuất ban đầu.</p> : (
                <div className="manager-detail-table-wrap"><table className="manager-detail-table ux-card-table" role="table">
                  <thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Trường</th><th role="columnheader" scope="col">Giá trị cũ</th><th role="columnheader" scope="col">Giá trị mới</th><th role="columnheader" scope="col">Lý do</th><th role="columnheader" scope="col">Người sửa</th><th role="columnheader" scope="col">Thời điểm</th></tr></thead>
                  <tbody role="rowgroup">{detail.changes.map((change) => <tr role="row" key={change.id}>
                    <td role="cell" data-label="Trường">{changeLabel(change)}</td><td role="cell" data-label="Giá trị cũ">{isNote(change) ? "" : change.old_value ?? "—"}</td><td role="cell" data-label="Giá trị mới">{isNote(change) ? "" : change.new_value ?? "—"}</td>
                    <td role="cell" data-label="Lý do">{change.reason}</td><td role="cell" data-label="Người sửa">{change.actor}</td><td role="cell" data-label="Thời điểm">{formatTime(change.created_at)}</td>
                  </tr>)}</tbody>
                </table></div>
              )}
            </section>
          </>
        )}
      </section>
    </div>
  );
}

export default function ManagerApproval({ me }) {
  const asAdmin = isAdminIntervention(me);
  const [search, setSearch] = useState("");
  const engagements = useMemo(
    () => (me?.engagements || []).filter((item) => item.roles?.includes("engagement_manager")),
    [me]
  );
  const clients = useMemo(() => [...new Map(engagements.map((item) => [item.client_id, {
    id: item.client_id, name: item.client_name || item.client_id,
  }])).values()], [engagements]);
  const [clientId, setClientId] = useState("");
  const [engagementId, setEngagementId] = useState("");
  const [batchId, setBatchId] = useState("");
  const [batches, setBatches] = useState([]);
  const [summary, setSummary] = useState(null);
  const [selectedIds, setSelectedIds] = useState([]);
  const [detailDocument, setDetailDocument] = useState(null);
  const [approveNote, setApproveNote] = useState("");
  const [returnReason, setReturnReason] = useState("");
  const [returnTo, setReturnTo] = useState("requester");
  const [overrideReasons, setOverrideReasons] = useState({});
  const [loadingBatches, setLoadingBatches] = useState(false);
  const [loadingSummary, setLoadingSummary] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);

  const availableEngagements = engagements.filter((item) => item.client_id === clientId);
  const pending = summary?.pending || [];
  const exceptions = summary?.exceptions || [];
  const visiblePending = pending.filter(item => matchesSearch(search, item.file_name, item.document_id, item.reviewed_by?.join(" ")));
  const visibleExceptions = exceptions.filter(item => matchesSearch(search, item.file_name, item.document_id, reasonLabel(item.reason)));
  const selectedEligible = pending.filter((item) => selectedIds.includes(item.document_id) && canApprove(item, overrideReasons));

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
    if (!clientId || !engagementId) { setBatches([]); return undefined; }
    setLoadingBatches(true);
    setError("");
    getManagerEngagementStatus(clientId, engagementId)
      .then((result) => {
        if (!active) return;
        setBatches(result.batches || []);
        setBatchId((current) => result.batches?.some((item) => item.batch_id === current) ? current : "");
      })
      .catch((err) => { if (active) setError(messageOf(err)); })
      .finally(() => { if (active) setLoadingBatches(false); });
    return () => { active = false; };
  }, [clientId, engagementId, revision]);

  useEffect(() => {
    let active = true;
    setSummary(null); setSelectedIds([]); setOverrideReasons({});
    if (!batchId) { setLoadingSummary(false); return undefined; }
    setLoadingSummary(true); setError("");
    getApprovalSummary(batchId)
      .then((result) => { if (active) setSummary(result); })
      .catch((err) => { if (active) setError(messageOf(err)); })
      .finally(() => { if (active) setLoadingSummary(false); });
    return () => { active = false; };
  }, [batchId, revision]);

  function toggleDocument(documentId, checked) {
    setSelectedIds((current) => checked ? [...new Set([...current, documentId])] : current.filter((id) => id !== documentId));
  }

  async function approveSelected() {
    const request = buildApproval(pending, selectedIds, overrideReasons, approveNote);
    if (!batchId || !request.document_ids.length || busy || (asAdmin && !request.note)) return;
    if (request.identity_overrides.length && !window.confirm(
      `${request.identity_overrides.length} chứng từ trùng định danh hóa đơn với chứng từ khác. Vẫn phê duyệt và ghi lại lý do?`)) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await approveDocuments(batchId, request);
      setNotice(`Đã phê duyệt ${result.document_ids?.length || 0} chứng từ.` +
        (result.excluded?.length ? ` Không duyệt: ${describeExcluded(result.excluded, pending).join("; ")}.` : ""));
      setSelectedIds([]); setApproveNote(""); setRevision((value) => value + 1);
    } catch (err) {
      const excluded = err?.payload?.details?.excluded;
      setError(excluded?.length ? `Chưa duyệt được: ${describeExcluded(excluded, pending).join("; ")}.` : messageOf(err));
    }
    finally { setBusy(false); }
  }

  async function rejectSelected() {
    if (!batchId || !selectedIds.length || !returnReason.trim() || busy) return;
    if (!window.confirm(`Từ chối ${selectedIds.length} chứng từ và chuyển về Requester?`)) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await rejectDocuments(batchId, selectedIds, returnReason);
      setNotice(`Đã từ chối ${result.document_ids?.length || 0} chứng từ. Requester nhận được lý do và có thể gửi lại.`);
      setSelectedIds([]); setReturnReason(""); setRevision((value) => value + 1);
    } catch (err) { setError(messageOf(err)); }
    finally { setBusy(false); }
  }

  async function retryException(item) {
    if (busy) return;
    let reason;
    if (asAdmin && !item.can_retry) {
      reason = window.prompt("Lý do xử lý lại chứng từ này:")?.trim();
      if (!reason) return;
    }
    setBusy(true); setError(""); setNotice("");
    try {
      if (item.can_retry) await retryJob(item.job_id);
      else await reprocessDocument(item.document_id, reason);
      setNotice(`Đã đưa ${item.file_name} vào hàng xử lý lại. Bấm Làm mới để xem kết quả.`);
      setRevision((value) => value + 1);
    } catch (err) { setError(messageOf(err)); }
    finally { setBusy(false); }
  }

  async function returnSelected() {
    if (!batchId || !selectedIds.length || !returnReason.trim() || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await returnDocumentsToRequester(batchId, selectedIds, returnReason, returnTo);
      setNotice(`Đã trả ${result.document_ids?.length || 0} chứng từ về ${returnTo === "reviewer" ? "Reviewer" : "Requester"} kèm lý do.`);
      setSelectedIds([]); setReturnReason(""); setRevision((value) => value + 1);
    } catch (err) { setError(messageOf(err)); }
    finally { setBusy(false); }
  }

  return (
    <section className="manager-approval">
      <div className="manager-approval-heading">
        <div><h1>Phê duyệt chứng từ</h1>
          <p className="muted">Manager kiểm tra bằng chứng gốc, dữ liệu OCR, giá trị Reviewer chỉnh sửa và lịch sử trước khi quyết định.</p></div>
        <button className="secondary" type="button" disabled={busy || loadingSummary}
          onClick={() => setRevision((value) => value + 1)}>Làm mới</button>
      </div>
      <p className="muted">Chỉ chứng từ đã phê duyệt mới được xuất dữ liệu.</p>
      {asAdmin && <div className="notice" role="note">{ADMIN_NOTICE}</div>}
      <div className="panel manager-approval-filters">
        <label>Khách hàng<select value={clientId} onChange={(event) => {
          const next = event.target.value; const scope = engagements.find((item) => item.client_id === next);
          setClientId(next); setEngagementId(scope?.engagement_id || ""); setBatchId("");
        }}><option value="">Chọn khách hàng</option>{clients.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label>Engagement<select value={engagementId} onChange={(event) => { setEngagementId(event.target.value); setBatchId(""); }}>
          <option value="">Chọn Engagement</option>{availableEngagements.map((item) => <option key={item.engagement_id} value={item.engagement_id}>{item.engagement_id}</option>)}
        </select></label>
        <label>Batch<select value={batchId} disabled={!engagementId || loadingBatches} onChange={(event) => setBatchId(event.target.value)}>
          <option value="">{loadingBatches ? "Đang tải..." : "Chọn Batch"}</option>{batches.map((item) => <option key={item.batch_id} value={item.batch_id}>{item.batch_id} · {item.total} chứng từ</option>)}
        </select></label>
      </div>
      {error && <div className="notice error" role="alert">{error}</div>}
      {notice && <div className="notice success" role="status">{notice}</div>}
      {!engagements.length && <div className="panel">Tài khoản chưa được cấp quyền Engagement Manager.</div>}
      {loadingSummary && <p className="empty">Đang tải danh sách chờ phê duyệt...</p>}
      {summary && <>
        <SearchForm value={search} onSearch={query => { setSearch(query); setSelectedIds([]); }} disabled={busy || loadingSummary}
          label="Tìm chứng từ phê duyệt" placeholder="Tên chứng từ, mã chứng từ, người kiểm duyệt…" scope="Tìm trong batch được chọn." />
        <div className="manager-approval-counts">
          <div className="panel"><span>Tổng chứng từ</span><strong>{summary.counts?.total ?? 0}</strong></div>
          <div className="panel"><span>Chờ Manager</span><strong>{pending.length}</strong></div>
          <div className="panel"><span>Ngoại lệ</span><strong>{exceptions.length}</strong></div>
        </div>
        <div className="panel">
          <div className="section-heading"><div><h2>Chờ phê duyệt</h2><p className="muted">Mở chi tiết để đối chiếu chứng từ gốc và dữ liệu cuối cùng.</p></div><span>{pending.length} chứng từ</span></div>
          {!visiblePending.length ? <p className="empty">Không có chứng từ chờ phê duyệt phù hợp.</p> : <div className="manager-approval-table-wrap">
            <table className="manager-approval-table ux-card-table" role="table"><thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Chọn</th><th role="columnheader" scope="col">Tên chứng từ</th><th role="columnheader" scope="col">Reviewer</th><th role="columnheader" scope="col">Chỉnh sửa</th><th role="columnheader" scope="col">Validation</th><th role="columnheader" scope="col">Điều kiện</th><th role="columnheader" scope="col">Chi tiết</th></tr></thead>
              <tbody role="rowgroup">{visiblePending.map((item) => <tr role="row" key={item.document_id}>
                <td role="cell" data-label="Chọn"><input type="checkbox" checked={selectedIds.includes(item.document_id)} disabled={busy}
                  onChange={(event) => toggleDocument(item.document_id, event.target.checked)} /></td>
                <td role="cell" data-label="Tên chứng từ"><strong>{item.file_name}</strong><small>{item.document_id}</small></td>
                <td role="cell" data-label="Reviewer">{item.reviewed_by?.join(", ") || "—"}</td><td role="cell" data-label="Chỉnh sửa">{item.corrections}</td>
                <td role="cell" data-label="Validation"><span>{item.document_verdict || "—"}</span>
                  {!!item.blocking?.length && <small className="manager-error">Blocking: {item.blocking.join(", ")}</small>}
                  {!!item.warnings?.length && <small className="manager-warning">Cảnh báo: {item.warnings.join(", ")}</small>}</td>
                <td role="cell" data-label="Điều kiện">{item.eligible ? <span className="manager-eligible">Đủ điều kiện</span> :
                  <span className="manager-ineligible">{reasonLabel(item.ineligible_reason) || "Chưa đủ điều kiện"}</span>}
                  <IdentityCollisions items={item.identity_collisions} />
                  {item.needs_override && <label className="manager-override">Lý do vẫn duyệt
                    <textarea rows={2} maxLength={1000} disabled={busy} value={overrideReasons[item.document_id] || ""}
                      onChange={(event) => setOverrideReasons((current) => ({ ...current, [item.document_id]: event.target.value }))} />
                  </label>}</td>
                <td role="cell" data-label="Chi tiết"><button className="secondary" type="button" onClick={() => setDetailDocument(item)}>Xem bằng chứng</button></td>
              </tr>)}</tbody>
            </table>
          </div>}
          <div className="manager-approval-actions">
            <label>{asAdmin ? "Lý do can thiệp (bắt buộc)" : "Ghi chú phê duyệt (không bắt buộc)"}<textarea rows={2} maxLength={2000} value={approveNote}
              onChange={(event) => setApproveNote(event.target.value)} disabled={busy} /></label>
            <button type="button" disabled={busy || !selectedEligible.length || (asAdmin && !approveNote.trim())} onClick={approveSelected}>
              Phê duyệt {selectedEligible.length} chứng từ đủ điều kiện
            </button>
            <label>Chuyển về<select value={returnTo} onChange={(event) => setReturnTo(event.target.value)} disabled={busy}>
              <option value="requester">Requester · Yêu cầu bổ sung / gửi lại</option>
              <option value="reviewer">Reviewer · Kiểm tra và chỉnh sửa lại</option>
            </select></label>
            <label>Lý do trả hoặc từ chối<textarea rows={2} maxLength={2000} value={returnReason}
              onChange={(event) => setReturnReason(event.target.value)} disabled={busy} /></label>
            <div className="manager-send-back">
              <button type="button" className="secondary" disabled={busy || !selectedIds.length || !returnReason.trim()}
                onClick={returnSelected}>Trả {selectedIds.length} chứng từ về {returnTo === "reviewer" ? "Reviewer" : "Requester"}</button>
              <button type="button" className="secondary manager-reject" disabled={busy || !selectedIds.length || !returnReason.trim()}
                onClick={rejectSelected}>Từ chối {selectedIds.length} chứng từ</button>
            </div>
          </div>
          {!!selectedIds.length && selectedEligible.length !== selectedIds.length &&
            <p className="manager-warning">Có {selectedIds.length - selectedEligible.length} chứng từ được chọn nhưng chưa đủ điều kiện phê duyệt; chúng sẽ không được gửi trong thao tác duyệt.</p>}
        </div>
        <div className="panel"><h2>Ngoại lệ</h2>
          {!visibleExceptions.length ? <p className="empty">Không có hồ sơ ngoại lệ phù hợp.</p> : <div className="manager-approval-table-wrap">
            <table className="manager-approval-table ux-card-table" role="table"><thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Tên chứng từ</th><th role="columnheader" scope="col">Trạng thái</th><th role="columnheader" scope="col">Lý do</th><th role="columnheader" scope="col">Xử lý</th></tr></thead>
              <tbody role="rowgroup">{visibleExceptions.map((item) => <tr role="row" key={item.document_id}><td role="cell" data-label="Tên chứng từ">{item.file_name}</td>
                <td role="cell" data-label="Trạng thái">{reviewStatusLabel(item.review_status || "NONE")}</td>
                <td role="cell" data-label="Lý do">{reasonLabel(item.reason)}{item.error_code && <small>Mã lỗi: {item.error_code} · lần thử {item.attempt_no}</small>}</td>
                <td role="cell" data-label="Xử lý">{item.can_retry || item.can_reprocess
                  ? <button className="secondary" type="button" disabled={busy} onClick={() => retryException(item)}>Xử lý lại</button>
                  : ["queued", "running"].includes(item.job_status) ? "Đang xử lý lại" : "—"}</td></tr>)}</tbody>
            </table></div>}
        </div>
      </>}
      {detailDocument && <ManagerDocumentDetail document={detailDocument} onClose={() => setDetailDocument(null)} />}
    </section>
  );
}
