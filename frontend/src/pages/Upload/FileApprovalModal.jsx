import { getDocument, GlobalWorkerOptions } from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import React, { useEffect, useRef, useState } from "react";
import { useConfirm } from "../../components/ConfirmationProvider";
import ExpandableText from "../../components/ExpandableText";
import {
  TRIAGE_OPTIONS, getBatchInspection, getInspectionState,
  getInspectionDocument, getInspectionJobs, saveTriage, restoreTriage, fetchOriginal,
  requesterScope, deleteRejectedSubmission,
} from "../../services/triageService";
import "../../styles/fileApprovalModal.css";
import {
  canSelectInspection,
  canAcceptInspection,
  canMarkInvalid,
  shouldPollInspection,
} from "./inspectionEligibility.js";
import { prepareOriginalPreview } from "./originalPreview.js";

const labels = {
  tax_invoice: "Hóa đơn GTGT", sales_invoice: "Hóa đơn bán hàng",
  adjustment_invoice: "Hóa đơn điều chỉnh", replacement_invoice: "Hóa đơn thay thế",
  state_budget_payment: "Chứng từ nộp NSNN", tax_notice: "Thông báo thuế",
  fee_receipt: "Biên lai phí, lệ phí", pit_withholding: "Chứng từ khấu trừ thuế TNCN",
  unknown: "Chưa xác định",
  ACCEPT: "Sẵn sàng tiếp nhận", DUPLICATE: "Trùng chứng từ",
  INVALID: "Sai dữ liệu / cần phân loại lại", IRRELEVANT: "Không liên quan",
  NEEDS_RESUBMISSION: "Cần bổ sung / gửi lại",
  READY_FOR_REVIEW: "Sẵn sàng xem xét", NEEDS_CORRECTION: "Cần chỉnh sửa",
  PROCESSING_ERROR: "Lỗi xử lý", WAITING_MANAGER_APPROVAL: "Chờ Manager phê duyệt",
  APPROVED: "Đã phê duyệt", IN_REVIEW: "Đang kiểm tra",
  MANUAL_INVESTIGATION: "Điều tra thủ công", PROCESSING_RETRY: "Chờ xử lý lại",
  passed: "Đạt", failed: "Thất bại", not_checked: "Chưa kiểm tra (không phải thất bại)",
  warning: "Cảnh báo", skipped: "Bỏ qua do thiếu dữ liệu",
  accepted: "Đã nhận", duplicate: "Trùng file", rejected: "Không tiếp nhận",
  unsupported_format: "Định dạng file không được hỗ trợ",
  archive_not_supported: "Không hỗ trợ file nén",
  empty_file: "File rỗng",
  unsupported_document: "Không hỗ trợ loại chứng từ này",
  extension_content_mismatch: "Phần mở rộng không khớp nội dung file",
  file_too_large: "File vượt quá dung lượng cho phép",
  unrelated_document: "Tài liệu không thuộc danh mục chứng từ thuế hỗ trợ",
  invalid_document_content: "Nội dung file không hợp lệ hoặc không đúng chuẩn hỗ trợ",
  ownership_mismatch: "Mã số thuế không khớp pháp nhân được phân cho batch",
  received: "Đã nhận", queued: "Đang chờ", running: "Đang xử lý",
  processing: "Đang xử lý", succeeded: "Hoàn tất",
  dead_letter: "Lỗi cuối", needs_ocr: "Cần OCR", quarantined: "Cách ly",
};
const label = (value) => labels[value] || value || "Chưa có";
const locked = new Set(["WAITING_MANAGER_APPROVAL", "APPROVED"]);
const date = (value) => value ? new Date(value).toLocaleString("vi-VN") : "Chưa có";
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
        const blob = await fetchOriginal(document.document_id, controller.signal);
        if (controller.signal.aborted) return;
        const prepared = await prepareOriginalPreview(blob, mime);
        if (controller.signal.aborted) return;
        if (prepared.content != null) {
          setPreview({ mime: prepared.mime, content: prepared.content });
        } else {
          url = URL.createObjectURL(prepared.blob);
          setPreview({ mime: prepared.mime, url });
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
  const confirmAction = useConfirm();
  const dialogRef = useRef(null);
  const [manifest, setManifest] = useState(null);
  const [batch, setBatch] = useState(null);
  const [selected, setSelected] = useState("");
  const [selectedDocuments, setSelectedDocuments] = useState([]);
  const [states, setStates] = useState({});
  const [document, setDocument] = useState(null);
  const [jobs, setJobs] = useState([]);
  const [decision, setDecision] = useState("ACCEPT");
  const [reason, setReason] = useState("");
  const [fieldIssues, setFieldIssues] = useState({});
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
        // Load persisted triage decisions before choosing which submissions remain actionable.
        const ids = [...new Set(rows.filter((row) => row.document_id).map((row) => row.document_id))];
        const next = {};
        for (let i = 0; i < ids.length && active; i += 6) {
          await Promise.all(ids.slice(i, i + 6).map(async (id) => {
            try { next[id] = await getInspectionState(id); }
            catch (err) { next[id] = { unavailable: err.message, unavailableStatus: err.status }; }
          }));
        }
        if (active) {
          setStates(next);
          const pendingRows = rows.filter((item) =>
            item.outcome === "rejected" ||
            !item.document_id || !next[item.document_id]?.triage_decision
          );
          setSelected((current) => pendingRows.some((item) => item.submission_id === current)
            ? current
            : (pendingRows.find((item) => item.submission_id === initialSubmissionId)
              || pendingRows.find((item) => item.document_id === initialDocumentId)
              || pendingRows[0])?.submission_id || "");
        }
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

  // Poll only pending, owned, accepted submissions. Do not reload the
  // modal/preview or reset a Requester's in-progress decision during polling.
  useEffect(() => {
    if (loading || busy || !manifest) return;
    const ids = [...new Set((manifest.items || [])
      .filter((item) => shouldPollInspection(item, states[item.document_id], me?.user_id))
      .map((item) => item.document_id))];
    if (!ids.length) return;
    let active = true;
    const timer = setTimeout(async () => {
      const next = {};
      for (let i = 0; i < ids.length && active; i += 6) {
        await Promise.all(ids.slice(i, i + 6).map(async (id) => {
          try {
            const state = await getInspectionState(id);
            if (state?.document_id === id) next[id] = state;
          } catch (err) {
            // Fail closed on read denial and retry transient errors next poll.
            next[id] = { unavailable: err.message, unavailableStatus: err.status };
          }
        }));
      }
      if (active) setStates((current) => ({ ...current, ...next }));
    }, 3000);
    return () => { active = false; clearTimeout(timer); };
  }, [manifest, states, me?.user_id, loading, busy]);

  const pendingRows = (manifest?.items || []).filter((item) =>
    item.outcome === "rejected" ||
    !item.document_id || !states[item.document_id]?.triage_decision
  );
  const row = pendingRows.find((item) => item.submission_id === selected);
  const documentId = row?.document_id;
  const selectedState = states[documentId];
  const detail = selectedState?.document_id === documentId && !selectedState?.unavailable
    ? selectedState : null;

  // Preview and job history have a separate lifecycle; the review data is
  // always derived from the same live state used for checkbox eligibility.
  useEffect(() => {
    let active = true;
    setDocument(null); setJobs([]); setDetailError("");
    setDecision("ACCEPT"); setReason(""); setFieldIssues({});
    if (!documentId) { setDetailLoading(false); return; }
    const old = states[documentId]?.triage_decision;
    const fallback = states[documentId]?.extraction_status === "needs_review" ? "INVALID" : "ACCEPT";
    setDecision(TRIAGE_OPTIONS.some(([key]) => key === old) ? old : fallback);
    setReason(states[documentId]?.triage_reason || "");
    setDetailLoading(true);
    Promise.allSettled([
      getInspectionDocument(documentId), getInspectionJobs(documentId),
    ]).then(([doc, history]) => {
      if (!active) return;
      if (doc.status === "fulfilled" && doc.value.document_id === documentId) setDocument(doc.value);
      if (history.status === "fulfilled") setJobs(history.value?.items || []);
      const failed = [doc, history].filter((r) => r.status === "rejected");
      if (failed.length) setDetailError(failed.map((r) => r.reason?.message || "API lỗi").join(" • "));
      setDetailLoading(false);
    });
    return () => { active = false; };
  }, [documentId, selected, revision]);

  const scope = requesterScope(me, batch);
  const owned = row?.outcome === "accepted" && row?.uploaded_by === me?.user_id;
  const selectableRows = (manifest?.items || []).filter((item) =>
    canSelectInspection(item, states[item.document_id], me?.user_id, Boolean(scope)));
  const selectableIds = new Set(selectableRows.map((item) => item.document_id));
  const selectedRows = selectedDocuments.filter((id) => selectableIds.has(id))
    .map((id) => selectableRows.find((item) => item.document_id === id)).filter(Boolean);
  const normalizedFieldIssues = Object.entries(fieldIssues)
    .filter(([fieldName, issueReason]) => fieldName.trim() && issueReason.trim())
    .map(([field_name, issueReason]) => ({ field_name, reason: issueReason.trim() }));
  const acceptSelectionValid = decision !== "ACCEPT" ||
   selectedRows.every((item) => canAcceptInspection(states[item.document_id]));
  const invalidSelectionValid = decision !== "INVALID" || (
    selectedRows.length === 1 && selectedRows[0]?.document_id === documentId &&
    canMarkInvalid(states[documentId]) &&
    normalizedFieldIssues.length > 0 &&
    normalizedFieldIssues.length === Object.keys(fieldIssues).length
  );
  const canOpenTriage = Boolean(scope && selectedDocuments.length > 0 &&
    selectedRows.length === selectedDocuments.length && !loading && !detailLoading && !busy);
  const canAcceptSelected = selectedRows.length > 0 && selectedRows.every((item) =>
    canAcceptInspection(states[item.document_id]));
  const canTriage = canOpenTriage && invalidSelectionValid &&
    (decision !== "ACCEPT" || canAcceptSelected);
  const returnNote = ["NEEDS_RESUBMISSION", "RETURNED"].includes(detail?.review_status)
    ? [...(detail.changes || [])].reverse().find((change) =>
        ["__manager_note__", "__review_note__"].includes(change.field_name))?.reason
    : null;

  async function deleteRejected(item) {
    if (!scope || item.outcome !== "rejected" || item.document_id || item.uploaded_by !== me?.user_id || busy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận chuyển vào thùng rác",
      message: `Chuyển tệp ${item.file_name} đang bị từ chối kỹ thuật vào thùng rác?`,
      confirmText: "Chuyển vào thùng rác",
    });
    if (!confirmed) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await deleteRejectedSubmission(item.submission_id);
      setNotice("Đã chuyển upload bị từ chối kỹ thuật vào thùng rác.");
      setSelected("");
      setRevision((value) => value + 1);
      onChanged?.();
    } catch (err) { setError(err.message || "Không thể xóa upload."); }
    finally { setBusy(false); }
  }
  async function restoreSelectedTriage() {
    if (
      !scope ||
      !row ||
      !documentId ||
      !["DUPLICATE", "IRRELEVANT"].includes(selectedState?.triage_decision) ||
      row.outcome === "rejected" ||
      row.outcome === "quarantined" ||
      busy
    ) return;

    const confirmed = await confirmAction({
      title: "Xác nhận khôi phục quyết định",
      message: `Khôi phục quyết định phân loại cho ${row.file_name}?`,
      confirmText: "Khôi phục",
    });
    if (!confirmed) return;
    setBusy(true);
    setError("");
    setNotice("");

    try {
      await restoreTriage(batchId, documentId);
      setNotice("Đã khôi phục quyết định. Chứng từ đang chờ Requester xác nhận lại.");
      setSelectedDocuments([]);
      setRevision((value) => value + 1);
      onChanged?.();
    } catch (err) {
      setError(err.message || "Không thể khôi phục quyết định.");
    } finally {
      setBusy(false);
    }
  }
  async function submit(event) {
    event.preventDefault();
    if (!canTriage) return;
    const actionName = decision === "ACCEPT" ? "xác nhận tiếp nhận" : "đánh dấu không liên quan";
    const confirmed = await confirmAction({
      title: "Xác nhận phân loại chứng từ",
      message: `Bạn có muốn ${actionName} ${selectedRows.length} chứng từ đã chọn không?`,
      confirmText: "Lưu quyết định",
    });
    if (!confirmed) return;
    setBusy(true); setNotice(""); setError("");
    let saved = 0;
    const failures = [];
    try {
      for (const item of selectedRows) {
        try {
          await saveTriage(batchId, item.document_id, decision, reason,
            decision === "INVALID" ? normalizedFieldIssues : []);
          saved += 1;
        } catch (err) {
          failures.push(item.file_name + ": " + (err.message || "API lỗi"));
        }
      }
      if (saved) setNotice("Đã lưu quyết định cho " + saved + "/" + selectedRows.length + " chứng từ được chọn.");
      if (failures.length) setError(failures.join(" • "));
      setSelectedDocuments([]);
      setRevision((value) => value + 1);
      onChanged?.();
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog className="g97-dialog" ref={dialogRef} aria-labelledby="g97-title"
      onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}>
      <div className="g97-head">
        <div>
          <h2 id="g97-title">Kiểm tra tiếp nhận chứng từ</h2>
          <p>Batch: {batchId}</p>
          <p>Hệ thống tự trích xuất sau upload. Chỉ quyết định sau khi dữ liệu trích xuất đã sẵn sàng.</p>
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
        <span>Tổng chứng từ <strong>{batch.total}</strong></span>
        <span>Người tạo batch <strong>{batch.created_by || "Chưa có thông tin"}</strong></span>
        <span>Thời điểm tạo batch <strong>{batch.created_at ? date(batch.created_at) : "Chưa có thông tin"}</strong></span>
      </div>}
      {error && <div role="alert" className="g97-error">{error}</div>}
      {notice && <div role="status" className="g97-notice">{notice}</div>}
      {loading && <p role="status">Đang tải trạng thái chứng từ...</p>}
      <div className="g97-body">
        <section className="g97-list" aria-label="Danh sách chứng từ">
          <h3>Chứng từ chưa xử lý ({pendingRows.length})</h3>
          {pendingRows.map((item) => {
            const state = states[item.document_id];
            const selectable = canSelectInspection(item, state, me?.user_id, Boolean(scope));
            return (
              <div key={item.submission_id} className="g97-file-row">
                <label className="g97-file-checkbox" title="Chọn chứng từ để áp dụng quyết định">
                  <input type="checkbox" checked={selectable && selectedDocuments.includes(item.document_id)}
                    disabled={!selectable || busy}
                    onChange={(event) => setSelectedDocuments((current) => event.target.checked
                      ? [...new Set([...current, item.document_id])]
                      : current.filter((id) => id !== item.document_id))} />
                  <span>Chọn</span>
                </label>
                <button type="button" className="g97-file"
                  aria-pressed={selected === item.submission_id} disabled={busy}
                  onClick={() => { setSelected(item.submission_id); setNotice(""); }}>
                  <strong>{item.file_name}</strong>
                  <small>Upload: {label(item.outcome)}</small>
                  {item.outcome === "rejected" && (
                    <small className="g97-error" role="alert">
                      Không tiếp nhận: {label(item.reason)}
                    </small>
                  )}
                  {item.outcome === "quarantined" && (
                    <small className="g97-error" role="alert">
                      File bị cách ly, không được xử lý: {label(item.reason)}
                    </small>
                  )}
                  <small>Xử lý: {label(state?.status || item.status)}</small>
                  <small>Extraction: {label(state?.extraction_status)}</small>
                  <small>Validation: {label(state?.document_verdict)}</small>
                  <small>{state?.unavailable ? "Không tải được trạng thái review"
                    : state?.review_status ? label(state.review_status)
                      : state?.review_queue ? label(state.review_queue)
                        : item.reason || label(state?.triage_decision)}</small>
                  {state?.triage_decision && <small>Đã quyết định: {label(state.triage_decision)} · không thể chọn lại</small>}
                  {!state?.unavailable && state?.document_type === "unknown" &&
                    <small>Chưa xác định loại chứng từ — có thể chọn Không liên quan / Yêu cầu bổ sung, hoặc Engagement Manager chạy phân loại lại.</small>}
                  {!state?.unavailable && !["succeeded", "needs_review"].includes(state?.extraction_status) &&
                    <small>Đang chờ trích xuất hoàn tất — chưa thể quyết định</small>}
                  {state?.extraction_status === "needs_review" && state?.document_type !== "unknown" &&
                    <small>Đã có dữ liệu nhưng cần kiểm tra; chỉ được chọn quyết định ngoại lệ, chưa thể Sẵn sàng tiếp nhận.</small>}
                  {["succeeded", "needs_review"].includes(state?.extraction_status) &&
                    state?.document_type !== "unknown" &&
                    !state?.fields?.some((field) => field.field_name !== "page_text") &&
                    <small>Không có trường có cấu trúc — cần xử lý lỗi trích xuất</small>}
                </button>
              </div>
            );
          })}
          {!loading && pendingRows.length === 0 && (
            <p>Tất cả chứng từ trong batch đã được Requester xử lý.</p>
          )}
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
            <dl>
              <dt>Document ID</dt><dd>{documentId || "Không tạo document"}</dd>
              <dt>Người gửi</dt><dd>{row.uploaded_by || "—"}</dd>
              <dt>Thời điểm gửi</dt><dd>{date(row.received_at)}</dd>
              <dt>Upload</dt><dd>{label(row.outcome)}</dd>
              <dt>Lý do upload</dt><dd>{row.reason || "—"}</dd>
              <dt>Pipeline</dt><dd>{label(detail?.status || row.status)}</dd>
              <dt>Loại chứng từ</dt><dd>{label(detail?.document_type || "unknown")}</dd>
              <dt>Extraction</dt><dd>{label(detail?.extraction_status)}</dd>
              <dt>Validation</dt><dd>{label(detail?.document_verdict)}</dd>
              <dt>Queue hệ thống</dt><dd>{label(detail?.review_queue)}</dd>
              <dt>Review status</dt><dd>{label(detail?.review_status)}</dd>
              <dt>Quyết định đã lưu</dt><dd>{detail?.triage_decision ? label(detail.triage_decision) : "Chưa ghi nhận triage"}</dd>
              <dt>Lý do triage</dt><dd>{detail?.triage_reason || "—"}</dd>
              <dt>Người ghi nhận</dt><dd>{detail?.triage_by || "—"}</dd>
              <dt>Thời điểm</dt><dd>{date(detail?.triage_at)}</dd>
            </dl>
            {!!detail?.fields?.length && (
              <div className="g97-extracted-fields">
                <h4>Dữ liệu trích xuất</h4>
                <table className="ux-card-table" role="table">
                  <thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Trường dữ liệu</th><th role="columnheader" scope="col">Giá trị trích xuất</th><th role="columnheader" scope="col">Trạng thái</th><th role="columnheader" scope="col">Độ tin cậy</th></tr></thead>
                  <tbody role="rowgroup">{detail.fields.map((field) => (
                    <tr role="row" key={field.id}>
                      <td role="cell" data-label="Trường dữ liệu"><code><ExpandableText>{field.field_name}</ExpandableText></code></td>
                      <td role="cell" data-label="Giá trị trích xuất" className="g97-wrap"><ExpandableText>{field.effective_value ?? field.normalized_value ?? field.raw_value ?? "—"}</ExpandableText></td>
                      <td role="cell" data-label="Trạng thái">{label(field.field_status)}</td>
                      <td role="cell" data-label="Độ tin cậy">{field.confidence == null ? "—" : (field.confidence * 100).toFixed(1) + "%"}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            )}
            {detailError && <p role="alert" className="g97-error">{detailError}</p>}
$1{selectedState?.unavailable && <p role="alert" className="g97-error">{selectedState.unavailable}</p>}
            {["DUPLICATE", "IRRELEVANT"].includes(selectedState?.triage_decision) &&
              row?.outcome !== "rejected" &&
              row?.outcome !== "quarantined" && (
                <div className="g97-actions">
                  <button
                    type="button"
                    className="secondary"
                    disabled={busy || !scope}
                    onClick={restoreSelectedTriage}
                  >
                    Khôi phục quyết định
                  </button>
                </div>
              )}
            {!!detail?.blocking?.length && <p className="g97-error">Blocking: {detail.blocking.join(", ")}</p>}
            {!!detail?.warnings?.length && <p className="g97-warn">Cảnh báo: {detail.warnings.join(", ")}</p>}
            {!!detail?.validations?.some((item) => ["failed", "warning", "not_checked"].includes(item.status)) && (
              <div className="g97-validation-details">
                <h4>Chi tiết Validation</h4>
                <ul>
                  {detail.validations.filter((item) => ["failed", "warning", "not_checked"].includes(item.status))
                    .map((item) => (
                      <li key={item.scope + ":" + item.id} className={item.status === "failed" ? "g97-error" : "g97-warn"}>
                        <strong>{item.rule_code}</strong> — {item.message || label(item.status)}
                        {item.details?.expected_value && <span> · Expected: {item.details.expected_value}</span>}
                        {item.details?.actual_value && <span> · Actual: {item.details.actual_value}</span>}
                      </li>
                    ))}
                </ul>
              </div>
            )}
            {detail?.document_verdict === "not_checked" && (
              <p className="g97-warn">
                Kiểm tra toàn chứng từ chưa được triển khai cho PDF/ảnh trong Sprint 4.
                Đây không phải lỗi validation; hệ thống vẫn kiểm tra các trường đã trích xuất
                và chuyển Reviewer đối chiếu bản gốc nếu không còn lỗi/cảnh báo khác.
              </p>
            )}
            {jobs.filter((job) => job.error).map((job, index) =>
              <p key={job.job_id || job.id || index} className="g97-error">
                <ExpandableText>{job.error.code}: {job.error.message}</ExpandableText></p>)}
            {returnNote && <p className="g97-warn">Lý do trả chứng từ: <ExpandableText>{returnNote}</ExpandableText></p>}
            {scope && owned && detail?.review_status === "NEEDS_RESUBMISSION" && onSupplement && (
              <button type="button" className="secondary" disabled={busy || loading}
                onClick={() => onSupplement(batch)}>Gửi chứng từ bổ sung vào batch này</button>
            )}
            {row.outcome !== "accepted" && <p>Biên nhận này chỉ xem, không thay đổi quyết định của tài liệu gốc.</p>}
            {scope && row.outcome === "rejected" && !row.document_id && row.uploaded_by === me?.user_id && (
              <button type="button" className="secondary" disabled={busy}
                onClick={() => deleteRejected(row)}>Xóa upload bị từ chối kỹ thuật</button>
            )}
            {locked.has(detail?.review_status) && <p>Chứng từ đã chuyển Manager; không được triage lại.</p>}
            {canOpenTriage && (
              <form onSubmit={submit} className="g97-form">
                <p>Đã chọn {selectedDocuments.length} chứng từ hợp lệ. Chọn checkbox ở danh sách bên trái để áp dụng hàng loạt.</p>
                <label><span>Quyết định tiếp nhận<span className="required-marker"> (*)</span></span>
                  <select value={decision} required onChange={(e) => { setDecision(e.target.value); setFieldIssues({}); setReason(""); }}>
                    {TRIAGE_OPTIONS.map(([key, name]) => (
                      <option key={key} value={key}
                        disabled={key === "ACCEPT" && !canAcceptSelected}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
                {decision === "ACCEPT" && !canAcceptSelected && (
                  <p className="g97-warn">Chứng từ được chọn phải trích xuất thành công và không còn blocking/cảnh báo để xác nhận tiếp nhận.</p>
                )}
                {decision === "INVALID" ? (
                  <>
                    <p>Chọn đúng các trường bị trích xuất sai. Mỗi trường cần có lý do để Reviewer biết nội dung cần sửa.</p>
                    {selectedRows.length !== 1 || selectedRows[0]?.document_id !== documentId ? (
                      <p className="g97-warn">Để đánh dấu sai dữ liệu, chỉ chọn một hóa đơn đang mở ở khung chi tiết.</p>
                    ) : (
                      <div className="g97-field-issues">
                        {(detail?.fields || []).filter((field) => field.field_name !== "page_text").map((field) => (
                          <div className="g97-field-issue" key={field.id}>
                            <label>
                              <input type="checkbox" checked={Object.prototype.hasOwnProperty.call(fieldIssues, field.field_name)}
                                onChange={(event) => setFieldIssues((current) => {
                                  const next = { ...current };
                                  if (event.target.checked) next[field.field_name] = "";
                                  else delete next[field.field_name];
                                  return next;
                                })} />
                              <code>{field.field_name}</code>
                            </label>
                            {Object.prototype.hasOwnProperty.call(fieldIssues, field.field_name) && (
                              <label><span>Lý do sai của {field.field_name}<span className="required-marker"> (*)</span></span>
                              <input value={fieldIssues[field.field_name]} maxLength={500} required
                                placeholder="Lý do sai của trường này"
                                onChange={(event) => setFieldIssues((current) => ({
                                  ...current, [field.field_name]: event.target.value,
                                }))} /></label>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </>
                ) : (
                  <label><span>Lý do{decision !== "ACCEPT" && <span className="required-marker"> (*)</span>} {decision !== "ACCEPT" ? "(bắt buộc)" : "(không bắt buộc)"}</span>
                    <textarea rows={3} maxLength={1000} required={decision !== "ACCEPT"}
                      value={reason} onChange={(e) => setReason(e.target.value)} />
                  </label>
                )}
                <button type="submit" disabled={!canTriage ||
                  (decision !== "ACCEPT" && decision !== "INVALID" && !reason.trim())}>
                  {decision === "ACCEPT" ? "Chuyển sang Reviewer · Sẵn sàng xem xét"
                    : decision === "INVALID" ? "Chuyển sang Reviewer · Cần chỉnh sửa"
                      : "Lưu quyết định cho " + selectedDocuments.length + " chứng từ"}
                </button>
                <p>Requester xác nhận kết quả trích xuất; Reviewer chịu trách nhiệm đối chiếu, chỉnh sửa và xác nhận trước khi gửi Manager.</p>
              </form>
            )}
          </>}
        </section>
      </div>
    </dialog>
  );
}
