import { resolveStatusLabel } from "../../constants/statusLabels.js";
import React, { useEffect, useMemo, useState } from "react";
import SearchForm from "../../components/SearchForm";
import { resolveFieldLabel } from "../../constants/fieldLabels.js";
import { matchesSearch } from "../../components/search.js";
import TablePagination, { useTablePagination } from "../../components/TablePagination";
import { useConfirm } from "../../components/ConfirmationProvider";
import ExpandableText from "../../components/ExpandableText";
import {
  approveDocuments, getApprovalSummary, getManagerEngagementStatus, returnDocumentsToRequester,
} from "../../services/approvalService";
import { getDocumentReview } from "../../services/reviewService";
import { OriginalPreview } from "../Review/ReviewDetail";
import "../../styles/managerApproval.css";
import {
  resolveValidationLabel,
  resolveValidationStatus,
} from "../../constants/validationLabels.js";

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
                        <th scope="col">Người rà soát chỉnh sửa</th>
                        <th scope="col">Giá trị hiệu lực</th>
                        <th scope="col">Nguồn</th>
                      </tr>
                    </thead>
                    <tbody role="rowgroup">
                      {(detail.fields || []).filter((field) => field.field_name !== "page_text").map((field) => (
                        <tr role="row" key={field.id}>
                          <td data-label="Trường"><code>{resolveFieldLabel(field.field_name)}</code></td>
                          <td data-label="OCR gốc"><ExpandableText>{field.raw_value ?? "—"}</ExpandableText></td>
                          <td data-label="Giá trị ban đầu"><ExpandableText>{field.original_value ?? "—"}</ExpandableText></td>
                          <td data-label="Người rà soát chỉnh sửa">
                            <ExpandableText>{field.corrected_value ?? "Chưa chỉnh sửa"}</ExpandableText>
                          </td>
                          <td data-label="Giá trị hiệu lực">
                            <strong><ExpandableText>{field.effective_value ?? "—"}</ExpandableText></strong>
                          </td>
                          <td data-label="Nguồn">
                            <ExpandableText>{resolveStatusLabel(field.extraction_method, "—")}
                            {field.confidence != null
                              ? ` · ${Math.round(field.confidence * 100)}%`
                              : ""}</ExpandableText>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            </div>
            <section className="manager-detail-section">
              <h3>Kiểm tra dữ liệu</h3>
              {!(detail.validations || []).length ? <p className="empty">Không có kết quả kiểm tra dữ liệu.</p> : (
                <ul>{detail.validations.map((item) => <li key={item.id}>
                  <strong title={item.rule_code}>
                    {resolveValidationLabel(item.rule_code)}
                  </strong>
                  {" · "}
                  {resolveValidationStatus(item.status)}
                  {" · "}
                  {item.message || "—"}
                </li>)}</ul>
              )}
              <p>
                Lỗi cần xử lý:{" "}
                {(detail.blocking || []).map(resolveValidationLabel).join(", ") || "Không có"}
                {" · "}
                Cảnh báo:{" "}
                {(detail.warnings || []).map(resolveValidationLabel).join(", ") || "Không có"}
              </p>
            </section>
            <section className="manager-detail-section">
              <h3>Lịch sử chỉnh sửa của người rà soát</h3>
              {!(detail.changes || []).length ? <p className="empty">Không có chỉnh sửa; dữ liệu đang dùng là kết quả trích xuất ban đầu.</p> : (
                <div className="manager-detail-table-wrap"><table className="manager-detail-table ux-card-table" role="table">
                  <thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Trường</th><th role="columnheader" scope="col">Giá trị cũ</th><th role="columnheader" scope="col">Giá trị mới</th><th role="columnheader" scope="col">Lý do</th><th role="columnheader" scope="col">Người sửa</th><th role="columnheader" scope="col">Thời điểm</th></tr></thead>
                  <tbody role="rowgroup">{detail.changes.map((change) => <tr role="row" key={change.id}>
                    <td role="cell" data-label="Trường"><ExpandableText>{resolveFieldLabel(change.field_name)}</ExpandableText></td><td role="cell" data-label="Giá trị cũ"><ExpandableText>{change.old_value ?? "—"}</ExpandableText></td><td role="cell" data-label="Giá trị mới"><ExpandableText>{change.new_value ?? "—"}</ExpandableText></td>
                    <td role="cell" data-label="Lý do"><ExpandableText>{change.reason}</ExpandableText></td><td role="cell" data-label="Người sửa"><ExpandableText>{change.actor}</ExpandableText></td><td role="cell" data-label="Thời điểm">{change.created_at || "—"}</td>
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
  const confirmAction = useConfirm();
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
  const visibleExceptions = exceptions.filter(item => matchesSearch(search, item.file_name, item.document_id, item.reason));
  const pendingPager = useTablePagination(visiblePending, `${batchId}:${search}`);
  const exceptionPager = useTablePagination(visibleExceptions, `${batchId}:${search}`);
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
    const confirmed = await confirmAction({
      title: "Xác nhận phê duyệt",
      message: `Bạn có muốn phê duyệt ${ids.length} chứng từ đủ điều kiện không?`,
      confirmText: "Phê duyệt",
    });
    if (!confirmed) return;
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
    const confirmed = await confirmAction({
      title: "Xác nhận trả chứng từ",
      message: `Trả ${selectedIds.length} chứng từ về ${returnTo === "reviewer" ? "Reviewer" : "Requester"}?`,
      confirmText: "Trả chứng từ",
    });
    if (!confirmed) return;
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
          <p className="muted">Manager kiểm tra bằng chứng gốc, dữ liệu OCR, giá trị Người rà soát chỉnh sửa và lịch sử trước khi quyết định.</p></div>
        <button className="secondary" type="button" disabled={busy || loadingSummary}
          onClick={() => setRevision((value) => value + 1)}>Làm mới</button>
      </div>
      <p className="muted">Chỉ chứng từ đã phê duyệt mới được xuất dữ liệu.</p>
      <div className="panel manager-approval-filters">
        <label>Khách hàng<select value={clientId} onChange={(event) => {
          const next = event.target.value; const scope = engagements.find((item) => item.client_id === next);
          setClientId(next); setEngagementId(scope?.engagement_id || ""); setBatchId("");
        }}><option value="">Chọn khách hàng</option>{clients.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label>Engagement<select value={engagementId} onChange={(event) => { setEngagementId(event.target.value); setBatchId(""); }}>
          <option value="">Chọn Engagement</option>{availableEngagements.map((item) => <option key={item.engagement_id} value={item.engagement_id}>{item.engagement_id}</option>)}
        </select></label>
        <label><span>Batch<span className="required-marker"> (*)</span></span><select value={batchId} required disabled={!engagementId || loadingBatches} onChange={(event) => setBatchId(event.target.value)}>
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
          {!pendingPager.total ? <p className="empty">Không có chứng từ chờ phê duyệt phù hợp.</p> : <div className="manager-approval-table-wrap">
            <table className="manager-approval-table ux-card-table" role="table"><thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Chọn</th><th role="columnheader" scope="col">Tên chứng từ</th><th role="columnheader" scope="col">Người rà soát</th><th role="columnheader" scope="col">Chỉnh sửa</th><th role="columnheader" scope="col">Kiểm tra dữ liệu</th><th role="columnheader" scope="col">Điều kiện</th><th role="columnheader" scope="col">Chi tiết</th></tr></thead>
              <tbody role="rowgroup">{pendingPager.items.map((item) => <tr role="row" key={item.document_id}>
                <td role="cell" data-label="Chọn"><input type="checkbox" checked={selectedIds.includes(item.document_id)} disabled={busy}
                  onChange={(event) => toggleDocument(item.document_id, event.target.checked)} /></td>
                <td role="cell" data-label="Tên chứng từ"><strong><ExpandableText>{item.file_name}</ExpandableText></strong><small><ExpandableText>{item.document_id}</ExpandableText></small></td>
                <td role="cell" data-label="Người rà soát"><ExpandableText>{item.reviewed_by?.join(", ") || "—"}</ExpandableText></td><td role="cell" data-label="Chỉnh sửa">{item.corrections}</td>
                <td role="cell" data-label="Kiểm tra dữ liệu"><span>{resolveValidationStatus(item.document_verdict)}</span>
                  {!!item.blocking?.length && <small className="manager-error"><ExpandableText>{`Lỗi cần xử lý: ${item.blocking.map(resolveValidationLabel).join(", ")}`}</ExpandableText></small>}
                  {!!item.warnings?.length && <small className="manager-warning"><ExpandableText>{`Cảnh báo: ${item.warnings.map(resolveValidationLabel).join(", ")}`}</ExpandableText></small>}</td>
                <td role="cell" data-label="Điều kiện">{item.eligible ? <span className="manager-eligible">Đủ điều kiện</span> :
                  <span className="manager-ineligible"><ExpandableText>{item.ineligible_reason || "Chưa đủ điều kiện"}</ExpandableText></span>}</td>
                <td role="cell" data-label="Chi tiết"><button className="secondary" type="button" onClick={() => setDetailDocument(item)}>Xem bằng chứng</button></td>
              </tr>)}</tbody>
            </table>
          </div>}
          <TablePagination total={pendingPager.total} offset={pendingPager.offset} limit={pendingPager.limit}
            onPageChange={pendingPager.setOffset} onPageSizeChange={pendingPager.setLimit}
            disabled={busy || loadingSummary} />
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
            <label><span>Lý do trả hồ sơ<span className="required-marker"> (*)</span></span><textarea rows={2} maxLength={2000} required value={returnReason}
              onChange={(event) => setReturnReason(event.target.value)} disabled={busy} /></label>
            <button type="button" className="secondary" disabled={busy || !selectedIds.length || !returnReason.trim()}
              onClick={returnSelected}>Trả {selectedIds.length} chứng từ về {returnTo === "reviewer" ? "Reviewer" : "Requester"}</button>
          </div>
          {!!selectedIds.length && selectedEligible.length !== selectedIds.length &&
            <p className="manager-warning">Có {selectedIds.length - selectedEligible.length} chứng từ được chọn nhưng chưa đủ điều kiện phê duyệt; chúng sẽ không được gửi trong thao tác duyệt.</p>}
        </div>
        <div className="panel"><h2>Ngoại lệ</h2>
          {!exceptionPager.total ? <p className="empty">Không có hồ sơ ngoại lệ phù hợp.</p> : <div className="manager-approval-table-wrap">
            <table className="manager-approval-table ux-card-table" role="table"><thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Tên chứng từ</th><th role="columnheader" scope="col">Trạng thái</th><th role="columnheader" scope="col">Lý do</th></tr></thead>
              <tbody role="rowgroup">{exceptionPager.items.map((item) => <tr role="row" key={item.document_id}><td role="cell" data-label="Tên chứng từ"><ExpandableText>{item.file_name}</ExpandableText></td>
                <td role="cell" data-label="Trạng thái">{resolveStatusLabel(item.review_status || item.review_queue, "—")}</td><td role="cell" data-label="Lý do"><ExpandableText>{resolveStatusLabel(item.reason, "—")}</ExpandableText></td></tr>)}</tbody>
            </table></div>}
          <TablePagination total={exceptionPager.total} offset={exceptionPager.offset} limit={exceptionPager.limit}
            onPageChange={exceptionPager.setOffset} onPageSizeChange={exceptionPager.setLimit}
            disabled={busy || loadingSummary} />
        </div>
      </>}
      {detailDocument && <ManagerDocumentDetail document={detailDocument} onClose={() => setDetailDocument(null)} />}
    </section>
  );
}
