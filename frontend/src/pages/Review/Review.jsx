
import React, { useEffect, useState } from "react";

import {
  REVIEW_QUEUES,
  getReviewQueue,
  getEngagementReviewStatus,
  markReadyForReview,
  submitReview,
} from "../../services/reviewService";


import "../../styles/review.css";
import ReviewDetail from "./ReviewDetail";

const PAGE_SIZE = 20;

export default function Review({ me }) {
  const [queue, setQueue] = useState("READY_FOR_REVIEW");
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
  const [selectedForReady, setSelectedForReady] = useState([]);
  const [readyReason, setReadyReason] = useState("Đã đối chiếu chứng từ gốc và xác nhận dữ liệu sau chỉnh sửa.");
  const [readyBusy, setReadyBusy] = useState(false);
  const [readyNotice, setReadyNotice] = useState("");
  const [readyError, setReadyError] = useState("");
  const [selectedForManager, setSelectedForManager] = useState([]);
  const [managerBusy, setManagerBusy] = useState(false);
  const [managerNotice, setManagerNotice] = useState("");
  const [managerError, setManagerError] = useState("");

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
  }, [queue, batchId, clientId, engagementId]);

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

  async function submitSelectedToManager() {
    if (!selectedForManager.length || managerBusy) return;
    const selected = [...selectedForManager];
    setManagerBusy(true);
    setManagerNotice("");
    setManagerError("");
    const submitted = [];
    const failures = [];
    try {
      for (const documentId of selected) {
        try {
          await submitReview(documentId, "WAITING_MANAGER_APPROVAL", "");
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
                  {(queue === "NEEDS_CORRECTION" || queue === "READY_FOR_REVIEW") && <th>Chọn</th>}
                  <th>Tên chứng từ</th>
                  <th>Trạng thái xử lý</th>
                  <th>Trạng thái kiểm duyệt</th>
                  <th>Người tải lên</th>
                  <th>Ngày tiếp nhận</th>
                  <th>Thao tác</th>
                </tr>
              </thead>

              <tbody>
                {items.map((item) => (
                  <tr key={item.document_id}>
                    {queue === "NEEDS_CORRECTION" && (
                      <td><input type="checkbox" checked={selectedForReady.includes(item.document_id)}
                        disabled={readyBusy}
                        onChange={(event) => setSelectedForReady((current) => event.target.checked
                          ? [...new Set([...current, item.document_id])]
                          : current.filter((id) => id !== item.document_id))} /></td>
                    )}
                    {queue === "READY_FOR_REVIEW" && (
                      <td><input type="checkbox" checked={selectedForManager.includes(item.document_id)}
                        disabled={managerBusy}
                        onChange={(event) => setSelectedForManager((current) => event.target.checked
                          ? [...new Set([...current, item.document_id])]
                          : current.filter((id) => id !== item.document_id))} /></td>
                    )}
                    <td>{item.file_name}</td>
                    <td>{item.status}</td>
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

        {queue === "READY_FOR_REVIEW" && (
          <div className="review-ready-action">
            <p>Chọn nhiều chứng từ đã kiểm tra và gửi đồng thời sang Engagement Manager. Backend vẫn kiểm tra validation và quyền trên từng chứng từ.</p>
            <button className="primary" disabled={managerBusy || !selectedForManager.length}
              onClick={submitSelectedToManager}>
              Gửi {selectedForManager.length} chứng từ đã chọn cho Manager
            </button>
            {managerNotice && <p role="status">{managerNotice}</p>}
            {managerError && <p className="review-error" role="alert">{managerError}</p>}
          </div>
        )}

        {queue === "NEEDS_CORRECTION" && (
          <div className="review-ready-action">
            <label>Lý do xác nhận đã đối chiếu
              <input value={readyReason} maxLength={1000} onChange={(event) => setReadyReason(event.target.value)} />
            </label>
            <button className="primary" disabled={readyBusy || !selectedForReady.length || !readyReason.trim()}
              onClick={moveSelectedToReady}>
              Đưa {selectedForReady.length} hồ sơ đã chọn vào Sẵn sàng xem xét
            </button>
            {readyNotice && <p role="status">{readyNotice}</p>}
            {readyError && <p className="review-error" role="alert">{readyError}</p>}
          </div>
        )}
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