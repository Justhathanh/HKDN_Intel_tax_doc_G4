import { getDocument, GlobalWorkerOptions } from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import React, { useEffect, useRef, useState } from "react";
import {
  TRIAGE_OPTIONS, getBatchInspection, getInspectionState,
  getInspectionDocument, getInspectionJobs, saveTriage, fetchOriginal,
  requesterScope,
} from "../../services/triageService";
import "../../styles/fileApprovalModal.css";

const labels = {
  ACCEPT: "Đã xác nhận tiếp nhận", DUPLICATE: "Trùng chứng từ",
  INVALID: "Không hợp lệ", IRRELEVANT: "Không liên quan",
  NEEDS_RESUBMISSION: "Cần bổ sung / gửi lại",
  READY_FOR_REVIEW: "Sẵn sàng xem xét", NEEDS_CORRECTION: "Cần chỉnh sửa",
  PROCESSING_ERROR: "Lỗi xử lý", WAITING_MANAGER_APPROVAL: "Chờ Manager phê duyệt",
  APPROVED: "Đã phê duyệt", IN_REVIEW: "Đang kiểm tra",
  MANUAL_INVESTIGATION: "Điều tra thủ công", PROCESSING_RETRY: "Chờ xử lý lại",
  accepted: "Đã nhận", duplicate: "Trùng file", rejected: "Không tiếp nhận",
  received: "Đã nhận", queued: "Đang chờ", running: "Đang xử lý",
  processing: "Đang xử lý", succeeded: "Hoàn tất", failed: "Thất bại",
  dead_letter: "Lỗi cuối", needs_ocr: "Cần OCR", passed: "Đạt",
  not_checked: "Chưa kiểm tra", warning: "Cảnh báo", quarantined: "Cách ly",
};
const label = (value) => labels[value] || value || "Chưa có";
const locked = new Set(["WAITING_MANAGER_APPROVAL", "APPROVED"]);
const date = (value) => value ? new Date(value).toLocaleString("vi-VN") : "Chưa có";

const reasonLabels = {
  same_hash_in_client: "File có nội dung trùng với chứng từ đã có của cùng khách hàng",
  same_hash_in_client_entity: "File trùng trong cùng khách hàng và pháp nhân được giao",
  reprocessing_existing_original: "Đang xử lý lại bản gốc bằng bộ trích xuất hiện tại",
  client_tax_id_mismatch: "Mã số thuế hóa đơn không thuộc pháp nhân được giao",
  client_tax_id_unverified: "Không đủ bằng chứng xác minh mã số thuế; hồ sơ được cách ly",
  ocr_timeout: "OCR quá thời gian xử lý; hồ sơ được cách ly",
  ocr_unavailable: "Dịch vụ OCR không khả dụng; hồ sơ được cách ly",
  parser_error: "Không thể phân tích cấu trúc chứng từ; hồ sơ được cách ly",
};
const fieldLabel = (name) => name;
const fieldStatusLabels = {
  present: "Có dữ liệu", missing: "Thiếu", not_present: "Không có trên chứng từ",
  needs_review: "Cần kiểm tra", conflict: "Xung đột",
};
const ruleLabels = {
  required_fields_present: "Thiếu trường bắt buộc",
  no_field_conflicts: "Có trường xung đột giữa các nguồn dữ liệu",
  ocr_field_confidence_thresholds: "Độ tin cậy OCR thấp ở một số trường",
  totals_consistent: "Tiền trước thuế + tiền thuế không khớp tổng thanh toán",
  field_conflict: "Có trường xung đột",
};
const ruleLabel = (code) => ruleLabels[code] || code;
const confidenceText = (value) => value == null ? "—"
  : value <= 1 ? `${Math.round(value * 100)}%` : String(value);
const SKIPPED = new Set(["passed", "skipped", "not_checked"]);

// Phân loại một biên nhận để gom số liệu tổng quát.
function summarize(items, states) {
  const result = { duplicate: 0, rejected: 0, ready: 0, correction: 0, error: 0, other: 0, loaded: true };
  for (const item of items || []) {
    if (item.outcome === "duplicate") { result.duplicate += 1; continue; }
    if (item.outcome === "rejected" || (item.outcome === "quarantined" && !item.pipeline_reason)) {
      result.rejected += 1;
      continue;
    }
    const state = states[item.document_id];
    const pipelineStatus = state?.status || item.status;
    if (pipelineStatus === "quarantined" || pipelineStatus === "rejected") {
      result.error += 1;
      continue;
    }
    if (!state) { result.loaded = false; continue; }
    if (state.review_queue === "READY_FOR_REVIEW") result.ready += 1;
    else if (state.review_queue === "NEEDS_CORRECTION") result.correction += 1;
    else if (state.review_queue === "PROCESSING_ERROR" || state.unavailable) result.error += 1;
    else result.other += 1;
  }
  return result;
}

function BatchSummary({ items, states }) {
  const sum = summarize(items, states);
  const chips = [
    ["ok", "Sẵn sàng xem xét", sum.ready], ["warn", "Cần chỉnh sửa", sum.correction],
    ["err", "Lỗi xử lý", sum.error], ["dup", "Trùng file", sum.duplicate],
    ["err", "Không tiếp nhận", sum.rejected], ["muted", "Khác / đã chuyển bước", sum.other],
  ].filter(([, , count]) => count > 0);
  return (
    <div className="g97-summary" role="status" aria-label="Tóm tắt kết quả xử lý batch">
      <strong>Kết quả tổng quát ({items?.length || 0} file)</strong>
      {chips.map(([tone, name, count]) =>
        <span key={name} className={`g97-chip g97-chip-${tone}`}>{name}: {count}</span>)}
      {!sum.loaded && <span className="g97-chip g97-chip-muted">Đang tải trạng thái từng file...</span>}
    </div>
  );
}

function ValidationIssues({ detail }) {
  const fieldById = new Map((detail?.fields || []).map((f) => [f.id, f]));
  const blocking = new Set(detail?.blocking || []);
  const issues = (detail?.validations || []).filter((v) => !SKIPPED.has(v.status));
  if (!issues.length) return null;
  return (
    <div className="g97-issues">
      <h4>Chi tiết kiểm tra dữ liệu</h4>
      {issues.map((v) => {
        const d = v.details || {};
        const field = v.extracted_field_id ? fieldById.get(v.extracted_field_id) : null;
        const lines = [];
        if (field) lines.push(`Trường: ${fieldLabel(field.field_name)}`);
        if (d.missing?.length) lines.push(`Thiếu: ${d.missing.map(fieldLabel).join(", ")}`);
        if (d.conflicts?.length) lines.push(`Xung đột: ${d.conflicts.map(fieldLabel).join(", ")}`);
        if (d.needs_review_fields?.length) {
          lines.push(`Cần kiểm tra: ${d.needs_review_fields.map(fieldLabel).join(", ")}`);
        }
        if (d.expected_value != null || d.actual_value != null) {
          lines.push(`Giá trị mong đợi: ${d.expected_value ?? "—"} • Thực tế: ${d.actual_value ?? "—"}`);
        }
        if (d.difference != null) lines.push(`Chênh lệch: ${d.difference} (cho phép ${d.tolerance ?? "—"})`);
        return (
          <div key={v.id} className={`g97-issue ${blocking.has(v.rule_code) ? "g97-error" : "g97-warn"}`}>
            <strong>{blocking.has(v.rule_code) ? "Chặn" : "Cảnh báo"}: {ruleLabel(v.rule_code)}</strong>
            {v.message && <div>{v.message}</div>}
            {lines.map((line) => <div key={line}>{line}</div>)}
            <small>Mã quy tắc: {v.rule_code}</small>
          </div>
        );
      })}
    </div>
  );
}

function ExtractedFields({ detail, title }) {
  const fields = detail?.fields || [];
  const failed = new Set((detail?.validations || [])
    .filter((v) => v.extracted_field_id && !SKIPPED.has(v.status)).map((v) => v.extracted_field_id));
  const present = fields.filter((f) => f.field_status === "present").length;
  const needsCheck = fields.filter((f) => ["missing", "conflict", "needs_review"].includes(f.field_status)).length;
  if (!fields.length) {
    return (
      <div className="g97-fields">
        <h4>{title}</h4>
        <p className="g97-muted">{detail?.extraction_status
          ? `Extraction: ${label(detail.extraction_status)} — chưa có bản ghi trường dữ liệu.`
          : "Chưa có kết quả trích xuất."}</p>
      </div>
    );
  }
  return (
    <div className="g97-fields">
      <h4>{title} ({fields.length} trường)</h4>
      <div className="g97-field-summary">
        <span>Đã nhận diện: <strong>{present}</strong></span>
        <span>Cần kiểm tra / chưa có: <strong>{needsCheck}</strong></span>
        <span>Extraction: <strong>{label(detail?.extraction_status)}</strong></span>
      </div>
      <div className="g97-fields-scroll">
        <table>
          <thead><tr>
            <th>field_name</th><th>effective_value</th><th>raw_value</th>
            <th>field_status</th><th>confidence</th><th>source</th>
          </tr></thead>
          <tbody>
            {fields.map((f) => {
              const bad = failed.has(f.id) || ["missing", "conflict", "needs_review"].includes(f.field_status);
              const value = f.effective_value ?? f.normalized_value ?? f.raw_value;
              const anchor = f.source_anchor || {};
              const source = [
                f.extraction_method,
                anchor.page_number != null ? `page ${anchor.page_number}` : null,
                anchor.line_number != null ? `line ${anchor.line_number}` : null,
              ].filter(Boolean).join(" · ") || "—";
              return (
                <tr key={f.id} className={bad ? "g97-row-bad" : ""}>
                  <td><code>{fieldLabel(f.field_name)}</code></td>
                  <td className="g97-field-value">{value ?? "—"}
                    {f.corrected_value != null && <small>Đã hiệu chỉnh bởi Reviewer</small>}</td>
                  <td className="g97-field-value">{f.raw_value ?? "—"}</td>
                  <td>{fieldStatusLabels[f.field_status] || f.field_status || "—"}</td>
                  <td>{confidenceText(f.confidence)}</td>
                  <td>{source}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

function PdfPreview({ url }) {
  const container = useRef(null);
  const [pdf, setPdf] = useState(null);
  const [pageNo, setPageNo] = useState(1);
  const [zoom, setZoom] = useState(1);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setPdf(null);
    setPageNo(1);
    setError("");

    const task = getDocument({
      url,
      isEvalSupported: false,
      enableXfa: false,
    });

    task.promise.then((doc) => {
      if (active) setPdf(doc);
    }).catch((err) => {
      if (active) setError(err.message);
    });

    return () => {
      active = false;
      task.destroy().catch(() => {});
    };
  }, [url]);

  useEffect(() => {
    if (!pdf || !container.current) return;

    let active = true;
    let renderTask;
    const host = container.current;

    async function render() {
      const page = await pdf.getPage(pageNo);
      if (!active) return;

      const base = page.getViewport({ scale: 1 });
      const scale = Math.min(
        (host.clientWidth || 500) / base.width,
        2
      ) * zoom;

      const viewport = page.getViewport({ scale });
      const canvas = document.createElement("canvas");

      canvas.width = Math.ceil(viewport.width);
      canvas.height = Math.ceil(viewport.height);
      canvas.style.display = "block";
      canvas.style.background = "white";

      host.replaceChildren(canvas);

      renderTask = page.render({
        canvasContext: canvas.getContext("2d"),
        viewport,
      });

      await renderTask.promise;
    }

    render().catch((err) => {
      if (active) setError(err.message);
    });

    return () => {
      active = false;
      renderTask?.cancel();
    };
  }, [pdf, pageNo, zoom]);

  return (
    <div>
      {error && <p className="g97-error">{error}</p>}

      {pdf && (
        <div className="g97-actions">
          <button type="button" className="secondary"
            disabled={pageNo <= 1}
            onClick={() => setPageNo(n => n - 1)}>
            Trước
          </button>

          <span>{pageNo} / {pdf.numPages}</span>

          <button type="button" className="secondary"
            disabled={pageNo >= pdf.numPages}
            onClick={() => setPageNo(n => n + 1)}>
            Tiếp
          </button>

          <button type="button" className="secondary"
            onClick={() => setZoom(z => Math.max(0.5, z - 0.25))}>
            −
          </button>

          <button type="button" className="secondary"
            onClick={() => setZoom(z => Math.min(2, z + 0.25))}>
            +
          </button>
        </div>
      )}

      {!pdf && !error && <p>Đang tải PDF...</p>}

      <div ref={container} style={{ overflow: "auto" }} />
    </div>
  );
}
function OriginalPreview({ document }) {
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    let url;
    setPreview(null);
    setError("");
    if (!document?.document_id) return;
    const mime = document.mime_type?.split(";")[0].toLowerCase();
    const allowed = ["application/pdf", "image/jpeg", "image/png", "application/xml", "text/xml"];
    if (!allowed.includes(mime)) {
      setError("Định dạng này không hỗ trợ xem trước.");
      return;
    }
    async function load() {
      try {
        const raw = await fetchOriginal(document.document_id, controller.signal);
        if (controller.signal.aborted) return;
        // Backend cố ý trả application/octet-stream (attachment, nosniff); kiểu thật lấy từ mime_type đã xác thực lúc upload.
        const blob = new Blob([raw], { type: mime });
        if (mime.endsWith("/xml")) {
          const content = await blob.text();
          if (!controller.signal.aborted) setPreview({ mime, content });
        } else {
          url = URL.createObjectURL(blob);
          setPreview({ mime, url });
        }
      } catch (err) {
        if (!controller.signal.aborted) setError(err.message);
      }
    }
    load();
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [document?.document_id, document?.mime_type]);

  if (error) return <p role="alert" className="g97-error">{error}</p>;
  if (!document) return <p>Chưa có tài liệu để xem trước.</p>;
  if (!preview) return <p>Đang tải file gốc...</p>;
  if (preview.content != null) return <pre className="g97-xml">{preview.content}</pre>;
  if (preview.mime === "application/pdf") {
    return (
      <>
        <a href={preview.url} target="_blank" rel="noopener noreferrer">Mở PDF trong tab mới</a>
        <PdfPreview url={preview.url} />
      </>
    );
  }
  return <img src={preview.url} alt={document.file_name || "Chứng từ gốc"} />;
}

export default function FileApprovalModal({
  batchId, initialDocumentId, initialSubmissionId, me, onClose, onChanged, onSupplement,
}) {
  const dialogRef = useRef(null);
  const [manifest, setManifest] = useState(null);
  const [batch, setBatch] = useState(null);
  const [selected, setSelected] = useState("");
  const [selectedSubmissionIds, setSelectedSubmissionIds] = useState([]);
  const [bulkDecision, setBulkDecision] = useState("");
  const [bulkReason, setBulkReason] = useState("");
  const [states, setStates] = useState({});
  const [detail, setDetail] = useState(null);
  const [document, setDocument] = useState(null);
  const [jobs, setJobs] = useState([]);
  const [decision, setDecision] = useState("");
  const [reason, setReason] = useState("");
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [detailError, setDetailError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  useEffect(() => {
    let active = true;
    async function load() {
      setLoading(true);
      setError("");
      try {
        const result = await getBatchInspection(batchId);
        if (!active) return;
        const rows = result.manifest?.items || [];
        setManifest(result.manifest);
        setBatch(result.batch);
        // Keep selection on refresh. Prefer the requested document and accepted receipts.
        setSelected((current) => (
          rows.find((row) => row.submission_id === initialSubmissionId)
          || rows.find((row) => row.submission_id === current)
          || rows.find((row) => row.document_id === initialDocumentId && row.outcome === "accepted")
          || rows.find((row) => row.document_id === initialDocumentId)
          || rows.find((row) => row.outcome === "accepted")
          || rows[0]
        )?.submission_id || "");
        // Limit simultaneous requests; the manifest has no per-document review metadata.
        const ids = [...new Set(rows.filter((row) => row.document_id).map((row) => row.document_id))];
        const next = {};
        for (let i = 0; i < ids.length && active; i += 6) {
          await Promise.all(ids.slice(i, i + 6).map(async (id) => {
            try { next[id] = await getInspectionState(id); }
            catch (err) { next[id] = { unavailable: err.message }; }
          }));
        }
        if (active) setStates(next);
      } catch (err) {
        if (active) {
          setManifest(null); setBatch(null); setStates({});
          setError(err.message || "Không thể tải batch.");
        }
      } finally {
        if (active) setLoading(false);
      }
    }
    load();
    return () => { active = false; };
  }, [batchId, initialDocumentId, initialSubmissionId, revision]);

  const row = manifest?.items?.find((item) => item.submission_id === selected);
  const documentId = row?.document_id;
  useEffect(() => {
    let active = true;
    setDocument(null); setDetail(null); setJobs([]); setDetailError("");
    setDecision(""); setReason("");
    if (!documentId) { setDetailLoading(false); return; }
    setDetailLoading(true);
    Promise.allSettled([
      getInspectionDocument(documentId), getInspectionState(documentId), getInspectionJobs(documentId),
    ]).then(([doc, review, history]) => {
      if (!active) return;
      if (doc.status === "fulfilled" && doc.value.document_id === documentId) setDocument(doc.value);
      if (review.status === "fulfilled" && review.value.document_id === documentId) {
        setDetail(review.value);
        const old = review.value.triage_decision;
        setDecision(TRIAGE_OPTIONS.some(([key]) => key === old) ? old : "");
        setReason(review.value.triage_reason || "");
      }
      if (history.status === "fulfilled") setJobs(history.value?.items || []);
      const failed = [doc, review, history].filter((r) => r.status === "rejected");
      if (failed.length) setDetailError(failed.map((r) => r.reason?.message || "API lỗi").join(" • "));
      setDetailLoading(false);
    });
    return () => { active = false; };
  }, [documentId, selected, revision]);

  // Refresh extraction data while the worker is still processing this document.
  useEffect(() => {
    const latestJob = jobs[jobs.length - 1];
    if (!documentId || !latestJob || !["queued", "running"].includes(latestJob.status)) return;
    let active = true;
    const timer = setTimeout(async () => {
      try {
        const [nextDetail, nextHistory] = await Promise.all([
          getInspectionState(documentId),
          getInspectionJobs(documentId),
        ]);
        if (!active || nextDetail.document_id !== documentId) return;
        setDetail(nextDetail);
        setJobs(nextHistory?.items || []);
        setStates((current) => ({ ...current, [documentId]: nextDetail }));
      } catch (err) {
        if (active) setDetailError(err.message || "Không thể cập nhật kết quả extraction.");
      }
    }, 2500);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [documentId, jobs, detail?.extraction_run_id, detail?.extraction_status]);

  const scope = requesterScope(me, batch);
  const owned = row?.outcome === "accepted" && row?.uploaded_by === me?.user_id;
  const canTriage = Boolean(scope && owned && detail?.document_id === documentId &&
    document?.document_id === documentId &&
    !locked.has(detail.review_status) && detail.status !== "quarantined" &&
    !loading && !detailLoading && !busy);
  const triageableRows = (manifest?.items || []).filter((item) => {
    const state = states[item.document_id];
    return item.outcome === "accepted" && item.document_id &&
      item.uploaded_by === me?.user_id && state &&
      !state.unavailable && !locked.has(state.review_status) &&
      state.status !== "quarantined" && state.status !== "rejected";
  });
  const triageableIds = new Set(triageableRows.map((item) => item.submission_id));
  const selectedBulkRows = (manifest?.items || []).filter((item) =>
    selectedSubmissionIds.includes(item.submission_id) && triageableIds.has(item.submission_id));
  const canBulkTriage = Boolean(scope && bulkDecision && !loading && !busy && selectedBulkRows.length > 0 &&
    selectedBulkRows.length === selectedSubmissionIds.length &&
    (bulkDecision === "ACCEPT" || bulkReason.trim()));

  const returnNote = detail?.review_status === "NEEDS_RESUBMISSION"
    ? [...(detail.changes || [])].reverse().find((change) => change.field_name === "__review_note__")?.reason
    : null;

  async function submit(event) {
    event.preventDefault();
    if (!canTriage || !decision) return;
    setBusy(true); setNotice(""); setError("");
    try {
      await saveTriage(batchId, documentId, decision, reason);
      setNotice("Backend đã lưu quyết định tiếp nhận.");
      setRevision((value) => value + 1);
      onChanged?.();
    } catch (err) {
      setError(err.message || "Không thể lưu quyết định.");
    } finally {
      setBusy(false);
    }
  }

  async function submitBulk(event) {
    event.preventDefault();
    if (!canBulkTriage || !bulkDecision) return;
    setBusy(true); setNotice(""); setError("");
    const results = await Promise.allSettled(selectedBulkRows.map((item) =>
      saveTriage(batchId, item.document_id, bulkDecision, bulkReason)));
    const succeeded = results.filter((result) => result.status === "fulfilled").length;
    const failed = results.map((result, index) => ({ result, item: selectedBulkRows[index] }))
      .filter(({ result }) => result.status === "rejected");
    const failedIds = failed.map(({ item }) => item.submission_id);
    setSelectedSubmissionIds(failedIds);
    setNotice(`Đã phân loại ${succeeded}/${selectedBulkRows.length} file.`);
    if (failed.length) {
      setError(failed.map(({ result, item }) =>
        `${item.file_name}: ${result.reason?.message || "Không thể lưu"}`).join(" • "));
    }
    setBusy(false);
    setRevision((value) => value + 1);
    onChanged?.();
  }

  return (
    <dialog className="g97-dialog" ref={dialogRef} aria-labelledby="g97-title"
      onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}>
      <div className="g97-head">
        <div>
          <h2 id="g97-title">Kiểm tra tiếp nhận chứng từ</h2>
          <p>Batch: {batchId}</p>
        </div>
        <div className="g97-actions">
          <button type="button" className="secondary" disabled={loading || busy}
            onClick={() => setRevision((v) => v + 1)}>Làm mới</button>
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>Đóng</button>
        </div>
      </div>
      {batch && <div className="g97-meta">
        <span>Client <strong>{scope?.client_name || batch.client_id}</strong></span>
        <span>Engagement <strong>{batch.engagement_id}</strong></span>
        <span>Tổng file <strong>{manifest?.items?.length ?? batch.total}</strong></span>
        <span>Người tạo batch <strong>{batch.created_by || "Ẩn theo phân quyền"}</strong></span>
        <span>Thời điểm tạo batch <strong>{batch.created_at ? date(batch.created_at) : "Chưa có"}</strong></span>
      </div>}
      {manifest && <BatchSummary items={manifest.items} states={states} />}
      {error && <div role="alert" className="g97-error">{error}</div>}
      {notice && <div role="status" className="g97-notice">{notice}</div>}
      {loading && <p role="status">Đang tải trạng thái từ Backend...</p>}
      <div className="g97-body">
        <section className="g97-list" aria-label="Danh sách chứng từ">
          <h3>Danh sách file ({manifest?.items?.length || 0})</h3>
          <div className="g97-bulk">
            <label className="g97-select-all">
              <input type="checkbox" checked={triageableRows.length > 0 &&
                triageableRows.every((item) => selectedSubmissionIds.includes(item.submission_id))}
                disabled={busy || !triageableRows.length}
                onChange={(event) => setSelectedSubmissionIds(event.target.checked
                  ? triageableRows.map((item) => item.submission_id) : [])} />
              Chọn tất cả file có thể phân loại ({selectedSubmissionIds.length} đã chọn)
            </label>
            <label>Quyết định cho các file đã chọn
              <select value={bulkDecision} onChange={(event) => setBulkDecision(event.target.value)}
                disabled={busy} required>
                <option value="">-- Chọn quyết định --</option>
                {TRIAGE_OPTIONS.map(([key, name]) =>
                  <option key={key} value={key}>{name}</option>)}
              </select>
            </label>
            {bulkDecision !== "ACCEPT" && <label>Lý do (bắt buộc)
              <textarea rows={2} maxLength={1000} value={bulkReason}
                onChange={(event) => setBulkReason(event.target.value)} disabled={busy} />
            </label>}
            <button type="button" disabled={!canBulkTriage} onClick={submitBulk}>
              Phân loại {selectedBulkRows.length} file
            </button>
          </div>
          {manifest?.items?.map((item) => {
            const state = states[item.document_id];
            const selectable = triageableIds.has(item.submission_id);
            return (
              <div key={item.submission_id}
                className={`g97-file-row${selected === item.submission_id ? " is-active" : ""}`}>
                <input aria-label={`Chọn ${item.file_name} để phân loại`} type="checkbox"
                  checked={selectedSubmissionIds.includes(item.submission_id)}
                  disabled={busy || !selectable}
                  onChange={(event) => setSelectedSubmissionIds((current) =>
                    event.target.checked
                      ? [...current, item.submission_id]
                      : current.filter((id) => id !== item.submission_id))} />
                <button type="button"
                  className={`g97-file${item.outcome === "duplicate" ? " g97-file-dup" : ""}`}
                  aria-pressed={selected === item.submission_id} disabled={busy}
                  onClick={() => { setSelected(item.submission_id); setNotice(""); }}>
                  <strong>{item.file_name}</strong>
                  <small>Upload: {label(item.outcome)}</small>
                  {item.outcome === "duplicate" ? (
                    <small>Biên nhận trùng — không tạo xử lý mới</small>
                  ) : (<>
                    <small>Xử lý: {label(state?.status || item.status)}</small>
                    <small>Extraction: {label(state?.extraction_status)}</small>
                    <small>Validation: {label(state?.document_verdict)}</small>
                    <small>{state?.unavailable ? "Không tải được trạng thái review"
                      : state?.review_status ? label(state.review_status)
                        : state?.review_queue ? label(state.review_queue)
                          : item.pipeline_reason
                            ? (reasonLabels[item.pipeline_reason] || item.pipeline_reason)
                            : reasonLabels[item.reason] || item.reason || label(state?.triage_decision)}</small>
                  </>)}
                </button>
              </div>
            );
          })}
          {!loading && !manifest?.items?.length && <p>Batch chưa có file tiếp nhận.</p>}
        </section>
        <section className="g97-preview" aria-label="Bản gốc">
          <h3>File gốc</h3>
          {row && <p className="g97-wrap">{row.file_name}</p>}
          {detailLoading ? <p>Đang tải chi tiết...</p>
            : <OriginalPreview key={documentId || "empty"} document={document} />}
        </section>
        <section className="g97-info" aria-label="Kiểm tra đầu vào">
          <h3>Thông tin và quyết định tiếp nhận</h3>
          {row && <>
            {row.outcome === "duplicate" && (
              <p className="g97-warn" role="note">
                <strong>Biên nhận trùng file.</strong> {reasonLabels[row.reason] || row.reason}. Hệ thống không tạo
                xử lý mới; các thông tin Pipeline, Extraction, Validation và dữ liệu trích xuất bên dưới là của
                chứng từ gốc đã có trong hệ thống.
              </p>
            )}
            <dl>
              <dt>{row.outcome === "duplicate" ? "Chứng từ gốc" : "Document ID"}</dt><dd>{documentId || "Không tạo document"}</dd>
              <dt>Người gửi</dt><dd>{row.uploaded_by || "—"}</dd>
              <dt>Thời điểm gửi</dt><dd>{date(row.received_at)}</dd>
              <dt>Upload</dt><dd>{label(row.outcome)}</dd>
              <dt>Lý do upload</dt><dd>{reasonLabels[row.reason] || row.reason || "—"}</dd>
              <dt>Lý do xử lý</dt><dd>{reasonLabels[row.pipeline_reason] || row.pipeline_reason || "—"}</dd>
              <dt>{row.outcome === "duplicate" ? "Pipeline (gốc)" : "Pipeline"}</dt><dd>{label(detail?.status || row.status)}</dd>
              <dt>{row.outcome === "duplicate" ? "Extraction (gốc)" : "Extraction"}</dt><dd>{label(detail?.extraction_status)}</dd>
              <dt>{row.outcome === "duplicate" ? "Validation (gốc)" : "Validation"}</dt><dd>{label(detail?.document_verdict)}</dd>
              <dt>{row.outcome === "duplicate" ? "Queue hệ thống (gốc)" : "Queue hệ thống"}</dt><dd>{label(detail?.review_queue)}</dd>
              <dt>{row.outcome === "duplicate" ? "Review status (gốc)" : "Review status"}</dt><dd>{label(detail?.review_status)}</dd>
              <dt>Quyết định đã lưu</dt><dd>{detail?.triage_decision ? label(detail.triage_decision) : "Chưa ghi nhận triage"}</dd>
              <dt>Lý do triage</dt><dd>{detail?.triage_reason || "—"}</dd>
              <dt>Người ghi nhận</dt><dd>{detail?.triage_by || "—"}</dd>
              <dt>Thời điểm</dt><dd>{date(detail?.triage_at)}</dd>
            </dl>
            {detailError && <p role="alert" className="g97-error">{detailError}</p>}
            {!detail?.validations?.length && !!detail?.blocking?.length &&
              <p className="g97-error">Chặn: {detail.blocking.map(ruleLabel).join(", ")}</p>}
            {!detail?.validations?.length && !!detail?.warnings?.length &&
              <p className="g97-warn">Cảnh báo: {detail.warnings.map(ruleLabel).join(", ")}</p>}
            <ValidationIssues detail={detail} />
            <ExtractedFields detail={detail}
              title={row.outcome === "duplicate" ? "Dữ liệu trích xuất của chứng từ gốc" : "Dữ liệu trích xuất (OCR)"} />
            {jobs.filter((job) => job.error).map((job, index) =>
              <p key={job.job_id || job.id || index} className="g97-error">
                {job.error.code}: {job.error.message}</p>)}
            {returnNote && <p className="g97-warn">Lý do reviewer yêu cầu bổ sung: {returnNote}</p>}
            {scope && owned && detail?.review_status === "NEEDS_RESUBMISSION" && onSupplement && (
              <button type="button" className="secondary" disabled={busy || loading}
                onClick={() => onSupplement(batch)}>Gửi chứng từ bổ sung vào batch này</button>
            )}
            {row.outcome !== "accepted" && <p>Biên nhận này chỉ xem, không thay đổi quyết định của tài liệu gốc.</p>}
            {locked.has(detail?.review_status) && <p>Chứng từ đã chuyển Manager; không được triage lại.</p>}
            {canTriage && (
              <form onSubmit={submit} className="g97-form">
                <label>Quyết định tiếp nhận
                  <select value={decision} onChange={(e) => setDecision(e.target.value)} required>
                    <option value="">-- Chọn quyết định --</option>
                    {TRIAGE_OPTIONS.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
                  </select>
                </label>
                <label>Lý do {decision !== "ACCEPT" ? "(bắt buộc)" : "(không bắt buộc)"}
                  <textarea rows={3} maxLength={1000} required={decision !== "ACCEPT"}
                    value={reason} onChange={(e) => setReason(e.target.value)} />
                </label>
                <button type="submit" disabled={busy || !decision || (decision !== "ACCEPT" && !reason.trim())}>
                  Lưu quyết định
                </button>
                <p>Hệ thống tự định tuyến reviewer queue; Requester không quyết định kết quả chuyên môn.</p>
              </form>
            )}
          </>}
        </section>
      </div>
    </dialog>
  );
}