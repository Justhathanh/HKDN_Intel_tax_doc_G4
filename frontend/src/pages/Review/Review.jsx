
import React, { useEffect, useState } from "react";

import {
  REVIEW_QUEUES,
  getReviewQueue,
  getEngagementReviewStatus,
  setReviewDoneBulk,
} from "../../services/reviewService";


import "../../styles/review.css";
import ReviewDetail from "./ReviewDetail";

const PAGE_SIZE = 20;

export default function Review({ me }) {
  const [queue, setQueue] = useState("ALL");
  const [clientId, setClientId] = useState("");
  const [engagementId, setEngagementId] = useState("");
  const [batchId, setBatchId] = useState("");
  const [batches, setBatches] = useState([]);
const [batchLoading, setBatchLoading] = useState(false);
const [batchError, setBatchError] = useState("");
  const [offset, setOffset] = useState(0);

  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selectedDocument, setSelectedDocument] = useState(null);
  const [selectedIds, setSelectedIds] = useState([]);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkError, setBulkError] = useState("");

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

  const allVisibleSelected = items.length > 0 && items.every((item) => selectedIds.includes(item.document_id));

  async function handleBulkState(action) {
    if (!selectedIds.length || bulkBusy) return;
    if (!window.confirm("Xác nhận cập nhật " + selectedIds.length + " chứng từ đã chọn?")) return;
    setBulkBusy(true);
    setBulkError("");
    try {
      await setReviewDoneBulk(selectedIds, action);
      setSelectedIds([]);
      setRefresh((value) => value + 1);
    } catch (err) {
      setBulkError(err.message || "Không thể cập nhật danh sách đã chọn.");
    } finally {
      setBulkBusy(false);
    }
  }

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
          limit: PAGE_SIZE,
          offset,
        });

        if (!active) return;

        setItems(result.items);
        setTotal(result.total);
      } catch (err) {
        if (!active) return;
      setError(
  err.status === 404
    ? "API Review chưa khả dụng trên Backend hiện tại."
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
  }, [queue, clientId, engagementId, batchId, offset, refresh]);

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

        {loading && <p>Đang tải dữ liệu...</p>}

        {error && (
          <div className="review-error" role="alert">
            {error}
          </div>
        )}

        {!loading && !error && items.length === 0 && (
          <p>Không có chứng từ trong danh sách này.</p>
        )}

        {!loading && !error && items.length > 0 && (
          <div className="review-table-wrapper">
            <table className="review-table">
              <thead>
                <tr>
                  <th><input type="checkbox" aria-label="Chọn tất cả chứng từ trên trang" checked={allVisibleSelected} onChange={(event) => setSelectedIds(event.target.checked ? [...new Set([...selectedIds, ...items.map((item) => item.document_id)])] : selectedIds.filter((id) => !items.some((item) => item.document_id === id)))} /></th>
                  <th>Tên chứng từ</th>
                  <th>Trạng thái xử lý</th>
                  <th>Queue</th>
                  <th>Trạng thái kiểm duyệt</th>
                  <th>Người tải lên</th>
                  <th>Ngày tiếp nhận</th>
                  <th>Thao tác</th>
                </tr>
              </thead>

              <tbody>
                {items.map((item) => (
                  <tr key={item.document_id}>
                    <td><input type="checkbox" aria-label="Chọn chứng từ" checked={selectedIds.includes(item.document_id)} onChange={(event) => setSelectedIds((current) => event.target.checked ? [...current, item.document_id] : current.filter((id) => id !== item.document_id))} /></td>
                    <td>{item.file_name}</td>
                    <td>{item.status}</td>
                    <td>{item.review_queue || "—"}</td>
                    <td>{item.review_status || "—"}</td>
                    <td>{item.uploaded_by}</td>

<td>
  {item.received_at
    ? new Date(
        item.received_at
      ).toLocaleString("vi-VN")
    : "—"}
</td>

<td>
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

        {selectedIds.length > 0 && (
          <div className="review-bulk-actions">
            <strong>Đã chọn {selectedIds.length} chứng từ</strong>
            {queue === "DONE" ? (
              <button disabled={bulkBusy} onClick={() => handleBulkState("REOPEN")}>Đưa lại vào Sẵn sàng xem xét</button>
            ) : (
              <button disabled={bulkBusy} onClick={() => handleBulkState("DONE")}>Đánh dấu Done</button>
            )}
            <button className="secondary" disabled={bulkBusy} onClick={() => setSelectedIds([])}>Bỏ chọn</button>
          </div>
        )}
        {bulkError && <div className="review-error" role="alert">{bulkError}</div>}

        <div className="review-pagination">
          <button
            className="secondary"
            disabled={loading || offset === 0}
            onClick={() =>
              setOffset(Math.max(0, offset - PAGE_SIZE))
            }
          >
            Trang trước
          </button>

          <span>
            Trang {Math.floor(offset / PAGE_SIZE) + 1}
            {" / "}
            {Math.max(1, Math.ceil(total / PAGE_SIZE))}
          </span>

          <button
            className="secondary"
            disabled={loading || offset + PAGE_SIZE >= total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            Trang sau
          </button>
        </div>
            </div>

      {selectedDocument && (
        <div className="review-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setSelectedDocument(null); }}>
        <div className="review-modal" role="dialog" aria-modal="true" aria-label="Chi tiết kiểm duyệt">
        <ReviewDetail
          key={selectedDocument.document_id}
          document={selectedDocument}
          onClose={() => setSelectedDocument(null)}
          onUpdated={() => {
            setSelectedDocument(null);
            setRefresh((value) => value + 1);
          }}
        />
        </div>
        </div>
      )}

    </section>
  );
}