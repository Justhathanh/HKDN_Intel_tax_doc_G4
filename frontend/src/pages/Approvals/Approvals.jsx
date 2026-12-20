import React, { useCallback, useEffect, useState } from "react";
import { apiRequest } from "../../services/api";
import { getDocumentExtraction, getDocumentOriginal } from "../../services/reviewService";

const panel = { background: "#fff", border: "1px solid #e2e8f0", borderRadius: 12, padding: 18 };
const button = { border: "1px solid #cbd5e1", borderRadius: 8, padding: "8px 12px", background: "#fff", cursor: "pointer" };

function ApprovalDocumentModal({ batchId, item, onClose, onChanged }) {
  const [document, setDocument] = useState(null);
  const [extraction, setExtraction] = useState(null);
  const [previewUrl, setPreviewUrl] = useState("");
  const [xmlText, setXmlText] = useState("");
  const [returnTo, setReturnTo] = useState("reviewer");
  const [reason, setReason] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let active = true;
    let objectUrl = "";
    const controller = new AbortController();
    async function load() {
      setLoading(true);
      setError("");
      try {
        const [doc, result, rawOriginal] = await Promise.all([
          apiRequest(`/documents/${encodeURIComponent(item.document_id)}`),
          getDocumentExtraction(item.document_id),
          getDocumentOriginal(item.document_id, controller.signal),
        ]);
        if (!active) return;
        setDocument(doc);
        setExtraction(result);
        const mime = (doc.mime_type || "").toLowerCase();
        const original = new Blob([rawOriginal], { type: doc.mime_type || rawOriginal.type });
        if (mime.includes("xml")) {
          setXmlText(await original.text());
        } else {
          objectUrl = URL.createObjectURL(original);
          setPreviewUrl(objectUrl);
        }
      } catch (err) {
        if (active && err.name !== "AbortError") setError(err.message || "Không tải được hồ sơ.");
      } finally {
        if (active) setLoading(false);
      }
    }
    load();
    return () => {
      active = false;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [item.document_id]);

  const act = async (kind) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (kind === "approve") {
        await apiRequest(`/batches/${encodeURIComponent(batchId)}/approve`, {
          method: "POST",
          body: JSON.stringify({ document_ids: [item.document_id] }),
        });
        setNotice("Đã gửi quyết định duyệt lên Backend.");
      } else {
        if (!reason.trim()) {
          setError("Cần ghi rõ lý do trả hồ sơ.");
          setBusy(false);
          return;
        }
        await apiRequest(`/batches/${encodeURIComponent(batchId)}/return`, {
          method: "POST",
          body: JSON.stringify({ document_ids: [item.document_id], to: returnTo, reason: reason.trim() }),
        });
        setNotice("Đã trả hồ sơ theo luồng đã chọn.");
      }
      await onChanged();
      onClose();
    } catch (err) {
      setError(err.message || "Không thực hiện được thao tác.");
    } finally {
      setBusy(false);
    }
  };

  const mime = (document?.mime_type || "").toLowerCase();
  const fields = extraction?.fields || [];
  return (
    <div role="dialog" aria-modal="true" aria-label="Chi tiết phê duyệt" style={{
      position: "fixed", inset: 0, zIndex: 1000, background: "rgba(15,23,42,.62)",
      display: "flex", alignItems: "center", justifyContent: "center", padding: 18,
    }}>
      <div style={{ ...panel, width: "min(1200px, 96vw)", maxHeight: "94vh", overflow: "auto" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
          <div><small>ENGAGEMENT MANAGER · APPROVAL</small><h2 style={{ margin: "4px 0" }}>{item.file_name}</h2></div>
          <button style={button} onClick={onClose}>Đóng</button>
        </div>
        {loading && <p>Đang tải bản gốc và dữ liệu trích xuất...</p>}
        {error && <p role="alert" style={{ color: "#b91c1c" }}>{error}</p>}
        {notice && <p role="status" style={{ color: "#047857" }}>{notice}</p>}
        {!loading && document && (
          <>
            <div style={{ display: "grid", gridTemplateColumns: "minmax(0,1.1fr) minmax(0,1fr)", gap: 16, marginTop: 16 }}>
              <section style={{ minWidth: 0 }}>
                <h3>Bản gốc</h3>
                {mime.includes("pdf") && previewUrl && <iframe title="Bản gốc PDF" src={previewUrl} style={{ width: "100%", height: 620, border: "1px solid #cbd5e1", borderRadius: 8 }} />}
                {mime.startsWith("image/") && previewUrl && <img alt="Bản gốc hóa đơn" src={previewUrl} style={{ width: "100%", maxHeight: 620, objectFit: "contain", border: "1px solid #cbd5e1", borderRadius: 8 }} />}
                {mime.includes("xml") && <pre style={{ maxHeight: 620, overflow: "auto", whiteSpace: "pre-wrap", background: "#f8fafc", padding: 12 }}>{xmlText}</pre>}
                <p><small>MST/đơn vị được giao phải được đối chiếu trước khi duyệt. Manager không chỉnh sửa dữ liệu OCR.</small></p>
              </section>
              <section style={{ minWidth: 0 }}>
                <h3>Kết quả trích xuất</h3>
                <div style={{ overflow: "auto", maxHeight: 620 }}>
                  <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                    <thead><tr><th style={{ textAlign: "left" }}>Trường</th><th style={{ textAlign: "left" }}>Giá trị</th><th>Trạng thái</th></tr></thead>
                    <tbody>{fields.map((field) => (
                      <tr key={field.id} style={{ borderTop: "1px solid #e2e8f0" }}>
                        <td style={{ padding: 7 }}>{field.field_name}</td>
                        <td style={{ padding: 7, overflowWrap: "anywhere" }}>{field.corrected_value ?? field.normalized_value ?? field.raw_value ?? "—"}</td>
                        <td style={{ padding: 7 }}>{field.field_status}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
                <h3>Validation</h3>
                {(extraction?.document_validations || []).map((v) => (
                  <p key={v.id} style={{ margin: "6px 0", fontSize: 13 }}>
                    <strong>{v.status}: {v.rule_code}</strong> {v.message || ""}
                  </p>
                ))}
              </section>
            </div>
            <div style={{ ...panel, marginTop: 16, background: "#f8fafc" }}>
              <strong>Quyết định</strong>
              <p style={{ margin: "6px 0 12px" }}>Điều kiện duyệt: {item.eligible ? "Đủ điều kiện" : item.ineligible_reason || "Chưa đủ điều kiện"}.</p>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                <button style={{ ...button, background: "#ecfdf5" }} disabled={busy || !item.eligible} onClick={() => act("approve")}>
                  {busy ? "Đang xử lý..." : "Duyệt hồ sơ"}
                </button>
                <select value={returnTo} onChange={(e) => setReturnTo(e.target.value)} style={{ padding: 8, borderRadius: 8 }}>
                  <option value="reviewer">Trả về Reviewer chỉnh sửa</option>
                  <option value="requester">Trả về Requester gửi lại</option>
                </select>
                <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Lý do trả hồ sơ..." style={{ flex: 1, minWidth: 220, padding: 8, border: "1px solid #cbd5e1", borderRadius: 8 }} />
                <button style={button} disabled={busy} onClick={() => act("return")}>Trả hồ sơ</button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

export default function ApprovalsPage() {
  const [batches, setBatches] = useState([]);
  const [selected, setSelected] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const history = await apiRequest("/submissions?limit=200&offset=0");
      const ids = [...new Set((history.items || []).map((row) => row.batch_id).filter(Boolean))];
      const summaries = await Promise.allSettled(ids.map((batchId) =>
        apiRequest(`/batches/${encodeURIComponent(batchId)}/approval-summary`)
      ));
      const next = summaries
        .filter((result) => result.status === "fulfilled")
        .map((result) => result.value)
        .filter((summary) => (summary.pending || []).length || (summary.exceptions || []).length);
      setBatches(next);
      if (summaries.some((result) => result.status === "rejected")) {
        setError("Một số batch không thể tải. Backend chỉ trả dữ liệu trong engagement được phân công.");
      }
    } catch (err) {
      setError(err.message || "Không tải được danh sách chờ duyệt.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  return (
    <section>
      <div className="enterprise-heading">
        <div><div className="eyebrow">ENGAGEMENT MANAGER</div><h1>Phê duyệt hồ sơ</h1>
          <p className="muted">Chỉ duyệt hồ sơ đã được Reviewer gửi lên và đủ điều kiện validation.</p></div>
        <button className="secondary" onClick={load} disabled={loading}>Làm mới</button>
      </div>
      {error && <div className="notice" role="alert">{error}</div>}
      {loading ? <p className="empty">Đang tải batch và trạng thái phê duyệt...</p> : batches.length === 0 ? (
        <div style={panel}><p className="empty">Không có hồ sơ chờ duyệt hoặc ngoại lệ trong các engagement được giao.</p></div>
      ) : batches.map((batch) => (
        <div key={batch.batch_id} style={{ ...panel, marginBottom: 14 }}>
          <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <div><strong>Batch {batch.batch_id}</strong><div><small>Client: {batch.client_id} · Engagement: {batch.engagement_id}</small></div></div>
            <div><small>Tổng hồ sơ: {batch.counts?.total ?? 0}</small></div>
          </div>
          <h3>Chờ phê duyệt ({batch.pending?.length || 0})</h3>
          {(batch.pending || []).map((item) => (
            <div key={item.document_id} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, borderTop: "1px solid #e2e8f0", padding: "10px 0" }}>
              <div style={{ minWidth: 0 }}><strong>{item.file_name}</strong><div><small>{item.eligible ? "Đủ điều kiện" : `Chưa đủ điều kiện: ${item.ineligible_reason}`} · Reviewer: {(item.reviewed_by || []).join(", ") || "—"} · Sửa: {item.corrections}</small></div></div>
              <button style={button} onClick={() => setSelected({ batchId: batch.batch_id, item })}>Mở hồ sơ</button>
            </div>
          ))}
          {!!batch.exceptions?.length && <>
            <h3>Ngoại lệ ({batch.exceptions.length})</h3>
            {batch.exceptions.map((item) => <div key={item.document_id} style={{ borderTop: "1px solid #e2e8f0", padding: "8px 0" }}>
              <strong>{item.file_name}</strong> <small>— {item.reason}</small>
            </div>)}
          </>}
        </div>
      ))}
      {selected && <ApprovalDocumentModal batchId={selected.batchId} item={selected.item}
        onClose={() => setSelected(null)} onChanged={load} />}
    </section>
  );
}
