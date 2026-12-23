import React, { useEffect, useMemo, useState } from "react";
import {
  approveDocuments, getApprovalSummary, getManagerEngagementStatus, returnDocumentsToRequester,
} from "../../services/approvalService";
import { getDocumentOriginal, getDocumentReview } from "../../services/reviewService";
import "../../styles/managerApproval.css";

function messageOf(error) {
  return error?.message || "Không thể thực hiện thao tác.";
}

function ManagerDocumentDetail({ document, onClose }) {
  const [detail, setDetail] = useState(null);
  const [originalUrl, setOriginalUrl] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    let objectUrl = "";
    const controller = new AbortController();
    Promise.allSettled([
      getDocumentReview(document.document_id),
      getDocumentOriginal(document.document_id, controller.signal),
    ]).then(([reviewResult, originalResult]) => {
      if (!active) return;
      if (reviewResult.status === "rejected") throw reviewResult.reason;
      if (originalResult.status === "fulfilled") {
        objectUrl = URL.createObjectURL(originalResult.value);
        setOriginalUrl(objectUrl);
      } else {
        setError("Không tải được bản gốc để xem trước: " + messageOf(originalResult.reason));
      }
      setDetail(reviewResult.value);
    }).catch((err) => {
      if (active) setError(messageOf(err));
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => {
      active = false;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [document.document_id]);

  const isPdf = /pdf/i.test(document.mime_type || "") || /\.pdf$/i.test(document.file_name || "");
  const isImage = /^image\//i.test(document.mime_type || "") || /\.(png|jpe?g|webp)$/i.test(document.file_name || "");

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
            <div className="manager-detail-grid">
              <section>
                <h3>Bằng chứng gốc</h3>
                {originalUrl && isPdf ? <iframe title="Chứng từ gốc" src={originalUrl} className="manager-original-preview" /> :
                  originalUrl && isImage ? <img src={originalUrl} alt="Chứng từ gốc" className="manager-original-image" /> :
                  <p className="empty">Không hỗ trợ xem trước định dạng này. Tệp gốc vẫn được bảo toàn trên hệ thống.</p>}
              </section>
              <section>
                <h3>Dữ liệu trích xuất và giá trị hiệu lực</h3>
                <div className="manager-detail-table-wrap">
                  <table className="manager-detail-table">
                    <thead><tr><th>Trường</th><th>OCR / Chuẩn hóa</th><th>Giá trị hiệu lực</th><th>Nguồn</th></tr></thead>
                    <tbody>{(detail.fields || []).filter((field) => field.field_name !== "page_text").map((field) => (
                      <tr key={field.id}>
                        <td><code>{field.field_name}</code></td>
                        <td>{field.normalized_value ?? field.raw_value ?? "—"}</td>
                        <td><strong>{field.effective_value ?? "—"}</strong>
                          {field.corrected_value != null && <small className="manager-corrected">Đã được Reviewer chỉnh sửa</small>}
                        </td>
                        <td>{field.extraction_method || "—"}{field.confidence != null ? ` · ${Math.round(field.confidence * 100)}%` : ""}</td>
                      </tr>
                    ))}</tbody>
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
                <div className="manager-detail-table-wrap"><table className="manager-detail-table">
                  <thead><tr><th>Trường</th><th>Giá trị cũ</th><th>Giá trị mới</th><th>Lý do</th><th>Người sửa</th><th>Thời điểm</th></tr></thead>
                  <tbody>{detail.changes.map((change) => <tr key={change.id}>
                    <td>{change.field_name}</td><td>{change.old_value ?? "—"}</td><td>{change.new_value ?? "—"}</td>
                    <td>{change.reason}</td><td>{change.actor}</td><td>{change.created_at || "—"}</td>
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
  const [loadingBatches, setLoadingBatches] = useState(false);
  const [loadingSummary, setLoadingSummary] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);

  const availableEngagements = engagements.filter((item) => item.client_id === clientId);
  const pending = summary?.pending || [];
  const exceptions = summary?.exceptions || [];
  const selectedEligible = pending.filter((item) => selectedIds.includes(item.document_id) && item.eligible);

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
    setSummary(null); setSelectedIds([]);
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
    const ids = selectedEligible.map((item) => item.document_id);
    if (!batchId || !ids.length || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await approveDocuments(batchId, ids, approveNote);
      setNotice(`Đã phê duyệt ${result.document_ids?.length || 0} chứng từ.` +
        (result.excluded?.length ? ` ${result.excluded.length} chứng từ bị loại do không đủ điều kiện.` : ""));
      setSelectedIds([]); setRevision((value) => value + 1);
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
        <div><div className="eyebrow">ENGAGEMENT APPROVAL</div><h1>Phê duyệt chứng từ</h1>
          <p className="muted">Manager kiểm tra bằng chứng gốc, dữ liệu OCR, giá trị Reviewer chỉnh sửa và lịch sử trước khi quyết định.</p></div>
        <button className="secondary" type="button" disabled={busy || loadingSummary}
          onClick={() => setRevision((value) => value + 1)}>Làm mới</button>
      </div>
      <div className="notice">Phê duyệt chỉ xác nhận kết quả nghiệp vụ. OCR không chạy lại; chỉ chứng từ đã APPROVED mới được Requester xuất dữ liệu.</div>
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
        <div className="manager-approval-counts">
          <div className="panel"><span>Tổng chứng từ</span><strong>{summary.counts?.total ?? 0}</strong></div>
          <div className="panel"><span>Chờ Manager</span><strong>{pending.length}</strong></div>
          <div className="panel"><span>Ngoại lệ</span><strong>{exceptions.length}</strong></div>
        </div>
        <div className="panel">
          <div className="section-heading"><div><h2>Chờ phê duyệt</h2><p className="muted">Mở chi tiết để đối chiếu chứng từ gốc và dữ liệu cuối cùng.</p></div><span>{pending.length} chứng từ</span></div>
          {!pending.length ? <p className="empty">Không có chứng từ chờ phê duyệt.</p> : <div className="manager-approval-table-wrap">
            <table className="manager-approval-table"><thead><tr><th>Chọn</th><th>Tên chứng từ</th><th>Reviewer</th><th>Chỉnh sửa</th><th>Validation</th><th>Điều kiện</th><th>Chi tiết</th></tr></thead>
              <tbody>{pending.map((item) => <tr key={item.document_id}>
                <td><input type="checkbox" checked={selectedIds.includes(item.document_id)} disabled={busy}
                  onChange={(event) => toggleDocument(item.document_id, event.target.checked)} /></td>
                <td><strong>{item.file_name}</strong><small>{item.document_id}</small></td>
                <td>{item.reviewed_by?.join(", ") || "—"}</td><td>{item.corrections}</td>
                <td><span>{item.document_verdict || "—"}</span>
                  {!!item.blocking?.length && <small className="manager-error">Blocking: {item.blocking.join(", ")}</small>}
                  {!!item.warnings?.length && <small className="manager-warning">Cảnh báo: {item.warnings.join(", ")}</small>}</td>
                <td>{item.eligible ? <span className="manager-eligible">Đủ điều kiện</span> :
                  <span className="manager-ineligible">{item.ineligible_reason || "Chưa đủ điều kiện"}</span>}</td>
                <td><button className="secondary" type="button" onClick={() => setDetailDocument(item)}>Xem bằng chứng</button></td>
              </tr>)}</tbody>
            </table>
          </div>}
          <div className="manager-approval-actions">
            <label>Ghi chú phê duyệt (không bắt buộc)<textarea rows={2} maxLength={2000} value={approveNote}
              onChange={(event) => setApproveNote(event.target.value)} disabled={busy} /></label>
            <button type="button" disabled={busy || !selectedEligible.length} onClick={approveSelected}>
              Phê duyệt {selectedEligible.length} chứng từ đủ điều kiện
            </button>
            <label>Chuyển về<select value={returnTo} onChange={(event) => setReturnTo(event.target.value)} disabled={busy}>
              <option value="requester">Requester · Yêu cầu bổ sung / gửi lại</option>
              <option value="reviewer">Reviewer · Kiểm tra và chỉnh sửa lại</option>
            </select></label>
            <label>Lý do trả hồ sơ<textarea rows={2} maxLength={2000} value={returnReason}
              onChange={(event) => setReturnReason(event.target.value)} disabled={busy} /></label>
            <button type="button" className="secondary" disabled={busy || !selectedIds.length || !returnReason.trim()}
              onClick={returnSelected}>Trả {selectedIds.length} chứng từ về {returnTo === "reviewer" ? "Reviewer" : "Requester"}</button>
          </div>
          {!!selectedIds.length && selectedEligible.length !== selectedIds.length &&
            <p className="manager-warning">Có {selectedIds.length - selectedEligible.length} chứng từ được chọn nhưng chưa đủ điều kiện phê duyệt; chúng sẽ không được gửi trong thao tác duyệt.</p>}
        </div>
        <div className="panel"><h2>Ngoại lệ</h2>
          {!exceptions.length ? <p className="empty">Không có hồ sơ ngoại lệ.</p> : <div className="manager-approval-table-wrap">
            <table className="manager-approval-table"><thead><tr><th>Tên chứng từ</th><th>Trạng thái</th><th>Lý do</th></tr></thead>
              <tbody>{exceptions.map((item) => <tr key={item.document_id}><td>{item.file_name}</td>
                <td>{item.review_status || item.review_queue || "—"}</td><td>{item.reason}</td></tr>)}</tbody>
            </table></div>}
        </div>
      </>}
      {detailDocument && <ManagerDocumentDetail document={detailDocument} onClose={() => setDetailDocument(null)} />}
    </section>
  );
}
