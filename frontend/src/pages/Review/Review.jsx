import { resolveStatusLabel } from "../../constants/statusLabels.js";

import SearchForm from "../../components/SearchForm";
import TablePagination from "../../components/TablePagination";
import ExpandableText from "../../components/ExpandableText";
import React, { useEffect, useState } from "react";
import { useConfirm } from "../../components/ConfirmationProvider";

import {
  REVIEW_QUEUES,
  getReviewQueue,
  getEngagementReviewStatus,
  markReadyForReview,
  submitReview,
} from "../../services/reviewService";


import "../../styles/review.css";
import ReviewDetail from "./ReviewDetail";
import { ADMIN_NOTICE, documentTypeLabel, formatTime, isAdminIntervention, reviewStatusLabel, withCurrent }
  from "./workflowLabels";

const UNASSIGNED = "__unassigned__";
const NO_FILTERS = { document_type: "", review_status: "", requester: "", assignee: "", min_wait_hours: "" };
const NO_OPTIONS = { document_types: [], review_statuses: [], requesters: [], assignees: [] };

export default function Review({ me }) {
  const asAdmin = isAdminIntervention(me);
  const confirmAction = useConfirm();
  const [queue, setQueue] = useState("READY_FOR_REVIEW");
  const [clientId, setClientId] = useState("");
  const [engagementId, setEngagementId] = useState("");
  const [batchId, setBatchId] = useState("");
  const [batches, setBatches] = useState([]);
const [batchLoading, setBatchLoading] = useState(false);
const [batchError, setBatchError] = useState("");
  const [offset, setOffset] = useState(0);
  const [filters, setFilters] = useState(NO_FILTERS);
  const [options, setOptions] = useState(NO_OPTIONS);
  const [limit, setLimit] = useState(20);

  const [items, setItems] = useState([]);
  const [search, setSearch] = useState("");
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selectedDocument, setSelectedDocument] = useState(null);
  const [selectedForReady, setSelectedForReady] = useState([]);
  const [readyReason, setReadyReason] = useState(
    asAdmin ? "" : "Đã đối chiếu chứng từ gốc và xác nhận dữ liệu sau chỉnh sửa.");
  const [readyBusy, setReadyBusy] = useState(false);
  const [readyNotice, setReadyNotice] = useState("");
  const [readyError, setReadyError] = useState("");
  const [selectedForManager, setSelectedForManager] = useState([]);
  const [managerReason, setManagerReason] = useState("");
  const [managerBusy, setManagerBusy] = useState(false);
  const [managerNotice, setManagerNotice] = useState("");
  const [managerError, setManagerError] = useState("");

  // Lọc và tìm kiếm chạy ở API trên toàn bộ queue, không lọc trên trang đã tải.
  function applySearch(query) {
    setSearch(query);
    setOffset(0);
    setSelectedForReady([]);
    setSelectedForManager([]);
  }

  function applyFilter(name, value) {
    setFilters((current) => ({ ...current, [name]: value }));
    setOffset(0);
  }

  const hasFilters = Object.values(filters).some(Boolean);
  const engagements = (me?.engagements || []).filter(
    (item) => item.roles?.includes("reviewer")
  );

  const clients = [
    ...new Map(
      engagements.map((item) => [
        item.client_id,
        {
          id: item.client_id,
          name: item.client_name,
        },
      ])
    ).values(),
  ];

  const availableEngagements = engagements.filter(
    (item) => !clientId || item.client_id === clientId
  );

useEffect(() => {
  let active = true;

  setBatches([]);
  setBatchId("");
  setBatchError("");
  setBatchLoading(false);

  const selectedEngagement = engagements.find(
    (item) => item.engagement_id === engagementId
  );

  const selectedClientId =
    clientId || selectedEngagement?.client_id;

  if (!selectedClientId || !engagementId) {
    return;
  }

  async function loadBatches() {
    setBatchLoading(true);

    try {
      const result = await getEngagementReviewStatus(
        selectedClientId,
        engagementId
      );

      if (!active) return;

      setBatches(result.batches || []);
    } catch (err) {
      if (!active) return;

      setBatchError(
        err.status === 404
          ? "API danh sách Batch chưa khả dụng."
          : err.message || "Không thể tải Batch."
      );
    } finally {
      if (active) setBatchLoading(false);
    }
  }

  loadBatches();

  return () => {
    active = false;
  };
}, [clientId, engagementId, me]);


  useEffect(() => {
    setSelectedForReady([]);
    setSelectedForManager([]);
    setReadyNotice("");
    setReadyError("");
    setManagerNotice("");
    setManagerError("");
  }, [queue, batchId, clientId, engagementId, filters, search]);

  useEffect(() => {
    let active = true;

    async function loadQueue() {
      setLoading(true);
      setError("");
      setItems([]);
      setTotal(0);

      try {
        const result = await getReviewQueue(queue, {
          client_id: clientId,
          engagement_id: engagementId,
          batch_id: batchId.trim(),
          document_type: filters.document_type,
          review_status: filters.review_status,
          requester: filters.requester,
          assignee: filters.assignee === UNASSIGNED ? "" : filters.assignee,
          unassigned: filters.assignee === UNASSIGNED,
          q: search,
          min_wait_hours: filters.min_wait_hours,
          limit,
          offset,
        });

        if (!active) return;

        setOptions(result.filter_options || NO_OPTIONS);

        // Hồ sơ rời queue làm trang cuối trống: lùi về trang cuối còn dữ liệu.
        if (!result.items.length && result.total > 0 && offset > 0) {
          setOffset(Math.floor((result.total - 1) / limit) * limit);
          return;
        }

        setItems(result.items);
        setTotal(result.total);
      } catch (err) {
        if (!active) return;
      setError(
  err.status === 404
    ? "Chức năng kiểm duyệt hiện chưa khả dụng."
    : err.message || "Không thể tải danh sách chứng từ."
);
      } finally {
        if (active) setLoading(false);
      }
    }

    loadQueue();

    return () => {
      active = false;
    };
  }, [queue, clientId, engagementId, batchId, filters, search, offset, limit, refresh]);

  async function submitSelectedToManager() {
    if (!selectedForManager.length || managerBusy || (asAdmin && !managerReason.trim())) return;
    const selected = [...selectedForManager];
    const confirmed = await confirmAction({
      title: "Xác nhận gửi chứng từ",
      message: `Gửi ${selected.length} chứng từ đã chọn sang Manager để phê duyệt?`,
      confirmText: "Gửi Manager",
    });
    if (!confirmed) return;
    setManagerBusy(true);
    setManagerNotice("");
    setManagerError("");
    const submitted = [];
    const failures = [];
    try {
      for (const documentId of selected) {
        try {
          await submitReview(documentId, "WAITING_MANAGER_APPROVAL", managerReason.trim());
          submitted.push(documentId);
        } catch (err) {
          failures.push({ documentId, message: err.message || "Không thể gửi Manager" });
        }
      }
      if (submitted.length) setManagerNotice("Đã gửi " + submitted.length + "/" + selected.length + " chứng từ sang Manager.");
      if (failures.length) setManagerError(failures.map((item) => item.documentId + ": " + item.message).join(" • "));
      setSelectedForManager(failures.map((item) => item.documentId));

      if (submitted.includes(selectedDocument?.document_id)) {
        setSelectedDocument(null);
      }
      setRefresh((value) => value + 1);
    } finally {
      setManagerBusy(false);
    }
  }

  async function moveSelectedToReady() {
    if (!selectedForReady.length || !readyReason.trim() || readyBusy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận chuyển hồ sơ",
      message: `Chuyển ${selectedForReady.length} hồ sơ đã chọn sang hàng đợi sẵn sàng xem xét?`,
      confirmText: "Chuyển hồ sơ",
    });
    if (!confirmed) return;
    setReadyBusy(true); setReadyNotice(""); setReadyError("");
    let moved = 0;
    const failures = [];
    try {
      for (const documentId of selectedForReady) {
        try { await markReadyForReview(documentId, readyReason.trim()); moved += 1; }
        catch (err) { failures.push(documentId + ": " + (err.message || "Không thể chuyển queue")); }
      }
      if (moved) setReadyNotice("Đã chuyển " + moved + "/" + selectedForReady.length + " hồ sơ sang Sẵn sàng xem xét.");
      if (failures.length) setReadyError(failures.join(" • "));
      setSelectedForReady([]);
      setRefresh((value) => value + 1);
    } finally { setReadyBusy(false); }
  }
  return (
    <section className="review-workspace">
      <div className="review-heading">
        <div>
          <h1>Kiểm duyệt & OCR</h1>
          <p>
            Đối chiếu chứng từ gốc và xác minh dữ liệu trích xuất.
          </p>
        </div>

        <button
          className="secondary"
          disabled={loading}
          onClick={() => setRefresh((value) => value + 1)}
        >
          Làm mới
        </button>
      </div>

      {asAdmin && <div className="review-warning" role="note">{ADMIN_NOTICE}</div>}

      <div className="review-filters">
        <label>
          Khách hàng
          <select
            value={clientId}
            onChange={(event) => {
              setClientId(event.target.value);
              setEngagementId("");
              setBatchId("");
              setOffset(0);
            }}
          >
            <option value="">Tất cả khách hàng</option>

            {clients.map((client) => (
              <option key={client.id} value={client.id}>
                {client.name}
              </option>
            ))}
          </select>
        </label>

        <label>
          Engagement
          <select
            value={engagementId}
            onChange={(event) => {
              setEngagementId(event.target.value);
              setBatchId("");
              setOffset(0);
            }}
          >
            <option value="">Tất cả Engagement</option>

            {availableEngagements.map((item) => (
              <option
                key={item.engagement_id}
                value={item.engagement_id}
              >
                {item.engagement_id}
              </option>
            ))}
          </select>
        </label>


<label>
  Batch ID

  <select
    value={batchId}
    disabled={!engagementId || batchLoading}
    onChange={(event) => {
      setBatchId(event.target.value);
      setOffset(0);
    }}
  >
    <option value="">
      {!engagementId
        ? "Chọn Engagement trước"
        : batchLoading
        ? "Đang tải Batch..."
        : "Tất cả Batch"}
    </option>

    {batches.map((batch) => (
      <option
        key={batch.batch_id}
        value={batch.batch_id}
      >
        {batch.batch_id} ({batch.total} chứng từ)
      </option>
    ))}
  </select>

  {batchError && (
    <small className="review-error">
      {batchError}
    </small>
  )}
</label>

        <label>
          Loại chứng từ
          <select value={filters.document_type}
            onChange={(event) => applyFilter("document_type", event.target.value)}>
            <option value="">Tất cả loại</option>
            {withCurrent(options.document_types, filters.document_type).map((value) => (
              <option key={value} value={value}>{documentTypeLabel(value)}</option>
            ))}
          </select>
        </label>

        <label>
          Trạng thái xử lý
          <select value={filters.review_status}
            onChange={(event) => applyFilter("review_status", event.target.value)}>
            <option value="">Tất cả trạng thái</option>
            {withCurrent(options.review_statuses, filters.review_status).map((value) => (
              <option key={value} value={value}>{reviewStatusLabel(value)}</option>
            ))}
          </select>
        </label>

        <label>
          Người gửi (Requester)
          <select value={filters.requester}
            onChange={(event) => applyFilter("requester", event.target.value)}>
            <option value="">Tất cả người gửi</option>
            {withCurrent(options.requesters, filters.requester).map((value) => (
              <option key={value} value={value}>{value}</option>
            ))}
          </select>
        </label>

        <label>
          Người xử lý (Reviewer)
          <select value={filters.assignee}
            onChange={(event) => applyFilter("assignee", event.target.value)}>
            <option value="">Tất cả người xử lý</option>
            <option value={UNASSIGNED}>Chưa có người xử lý</option>
            {withCurrent(options.assignees, filters.assignee === UNASSIGNED ? "" : filters.assignee).map((value) => (
              <option key={value} value={value}>{value}</option>
            ))}
          </select>
        </label>

        <label>Thời gian chờ (trong hàng đợi)
          <select value={filters.min_wait_hours} onChange={event => applyFilter("min_wait_hours", event.target.value)}>
            <option value="">Tất cả</option><option value="1">Từ 1 giờ</option>
            <option value="24">Từ 24 giờ</option><option value="48">Từ 48 giờ</option><option value="72">Từ 72 giờ</option>
          </select>
        </label>
        {hasFilters && (
          <button type="button" className="secondary review-clear-filters"
            onClick={() => { setFilters(NO_FILTERS); setOffset(0); }}>
            Bỏ lọc
          </button>
        )}

      </div>

      <div className="review-tabs">
        {REVIEW_QUEUES.map((item) => (
          <button
            key={item.value}
            className={
              queue === item.value
                ? "review-tab active"
                : "review-tab"
            }
            onClick={() => {
              setQueue(item.value);
              setOffset(0);
            }}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div className="review-panel">
        <h2>Danh sách chứng từ</h2>
       <p>Tổng số: {error || loading ? "—" : total}</p>
        <SearchForm value={search} onSearch={applySearch} disabled={loading || readyBusy || managerBusy}
          label="Tìm chứng từ kiểm duyệt" placeholder="Tên chứng từ, mã chứng từ đầy đủ, người gửi…" scope="Tìm trong toàn bộ danh sách đang lọc." />

        {loading && <p>Đang tải dữ liệu...</p>}

        {error && (
          <div className="review-error" role="alert">
            {error}
          </div>
        )}

        {!loading && !error && items.length === 0 && (
          <p>Không tìm thấy chứng từ phù hợp.</p>
        )}

        {!loading && !error && items.length > 0 && (
          <div className="review-table-wrapper">
            <table className="review-table ux-card-table" role="table">
              <thead role="rowgroup">
                <tr role="row">
                  {(queue === "NEEDS_CORRECTION" || queue === "READY_FOR_REVIEW") && <th role="columnheader" scope="col">Chọn</th>}
                  <th role="columnheader" scope="col">Tên chứng từ</th>
                  <th role="columnheader" scope="col">Loại chứng từ</th>
                  <th role="columnheader" scope="col">Trạng thái xử lý</th>
                   <th role="columnheader" scope="col">Trạng thái kiểm duyệt</th>
                  <th role="columnheader" scope="col">Người gửi</th>
                  <th role="columnheader" scope="col">Người xử lý</th>
                  <th role="columnheader" scope="col">Ngày tiếp nhận</th>
                   <th role="columnheader" scope="col">Thời gian chờ</th>
                  <th role="columnheader" scope="col">Thao tác</th>
                </tr>
              </thead>

              <tbody role="rowgroup">
                {items.map((item) => (
                  <tr role="row" key={`${item.document_id}:${item.batch_id}`}>
                    {queue === "NEEDS_CORRECTION" && (
                      <td role="cell" data-label="Chọn"><input type="checkbox" checked={selectedForReady.includes(item.document_id)}
                        disabled={readyBusy}
                        onChange={(event) => setSelectedForReady((current) => event.target.checked
                          ? [...new Set([...current, item.document_id])]
                          : current.filter((id) => id !== item.document_id))} /></td>
                    )}
                    {queue === "READY_FOR_REVIEW" && (
                      <td role="cell" data-label="Chọn"><input type="checkbox" checked={selectedForManager.includes(item.document_id)}
                        disabled={managerBusy}
                        onChange={(event) => setSelectedForManager((current) => event.target.checked
                          ? [...new Set([...current, item.document_id])]
                          : current.filter((id) => id !== item.document_id))} /></td>
                    )}
                    <td role="cell" data-label="Tên chứng từ"><ExpandableText>{item.file_name}</ExpandableText></td>
                    <td role="cell" data-label="Loại chứng từ">{documentTypeLabel(item.document_type)}</td>
                    <td role="cell" data-label="Trạng thái xử lý">{resolveStatusLabel(item.status)}</td>
                    <td role="cell" data-label="Trạng thái kiểm duyệt">{reviewStatusLabel(item.review_status || "NONE")}</td>
                    <td role="cell" data-label="Người gửi"><ExpandableText>{item.submitted_by?.join(", ") || item.uploaded_by}</ExpandableText></td>
                    <td role="cell" data-label="Người xử lý"><ExpandableText>{item.assigned_to || "—"}</ExpandableText></td>

<td role="cell" data-label="Ngày tiếp nhận">
  {formatTime(item.received_at)}
</td>

<td role="cell" data-label="Thời gian chờ">{item.queue_wait_seconds == null ? "Chưa rõ" : `${Math.floor(item.queue_wait_seconds / 3600)} giờ ${Math.floor(item.queue_wait_seconds % 3600 / 60)} phút`}</td>
<td role="cell" data-label="Thao tác">
  <button
    className="secondary"
    onClick={() => setSelectedDocument(item)}
  >
    Kiểm duyệt
  </button>
</td>

</tr>

                ))}
              </tbody>
            </table>
          </div>
        )}

        {queue === "READY_FOR_REVIEW" && (
          <div className="review-ready-action">
            <p>Chọn các chứng từ đã kiểm tra để gửi đồng thời cho Manager.</p>
            {asAdmin && (
              <label>Lý do can thiệp (bắt buộc)
                <input value={managerReason} maxLength={2000} onChange={(event) => setManagerReason(event.target.value)} />
              </label>
            )}
            <button className="primary" disabled={managerBusy || !selectedForManager.length || (asAdmin && !managerReason.trim())}
              onClick={submitSelectedToManager}>
              Gửi {selectedForManager.length} chứng từ đã chọn cho Manager
            </button>
            {managerNotice && <p role="status">{managerNotice}</p>}
            {managerError && <p className="review-error" role="alert">{managerError}</p>}
          </div>
        )}

        {queue === "NEEDS_CORRECTION" && (
          <div className="review-ready-action">
            <label><span>Lý do xác nhận đã đối chiếu<span className="required-marker"> (*)</span></span>
              <input value={readyReason} maxLength={1000} required onChange={(event) => setReadyReason(event.target.value)} />
            </label>
            <button className="primary" disabled={readyBusy || !selectedForReady.length || !readyReason.trim()}
              onClick={moveSelectedToReady}>
              Đưa {selectedForReady.length} hồ sơ đã chọn vào Sẵn sàng xem xét
            </button>
            {readyNotice && <p role="status">{readyNotice}</p>}
            {readyError && <p className="review-error" role="alert">{readyError}</p>}
          </div>
        )}
        <TablePagination
          total={total}
          offset={offset}
          limit={limit}
          disabled={loading}
          onPageChange={setOffset}
          onPageSizeChange={(value) => { setLimit(value); setOffset(0); }}
        />
            </div>

      {selectedDocument && (
        <ReviewDetail
          key={selectedDocument.document_id}
          document={selectedDocument}
          onClose={() => setSelectedDocument(null)}
          onUpdated={() => {
            setSelectedDocument(null);
            setRefresh((value) => value + 1);
          }}
        />
      )}

    </section>
  );
}