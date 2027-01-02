import React, { useEffect, useMemo, useState } from "react";
import SearchForm from "../../components/SearchForm";
import { matchesSearch } from "../../components/search.js";
import TablePagination, { useTablePagination } from "../../components/TablePagination";
import { useConfirm } from "../../components/ConfirmationProvider";
import ExpandableText from "../../components/ExpandableText";
import { apiRequest } from "../../services/api";
import { createExport, downloadExport, listExports } from "../../services/exportService";
import "../../styles/managerApproval.css";

const APPROVED = "APPROVED";

export default function Exports({ me }) {
  const confirmAction = useConfirm();
  const [submissions, setSubmissions] = useState([]);
  const [batchStats, setBatchStats] = useState({});
  const [batchId, setBatchId] = useState("");
  const [format, setFormat] = useState("csv");
  const [spreadsheetId, setSpreadsheetId] = useState("");
  const [sheetName, setSheetName] = useState("approved_documents");
  const [jobs, setJobs] = useState([]);
  const [search, setSearch] = useState("");
  const [sheetHistory, setSheetHistory] = useState([]);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [google, setGoogle] = useState(null);
  const [googleBusy, setGoogleBusy] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const code = params.get("code"), state = params.get("state"), denied = params.get("error");
    const expected = sessionStorage.getItem("thtax.google_sheets_state");
    if (code || denied || state) {
      window.history.replaceState({}, document.title, window.location.pathname);
      sessionStorage.removeItem("thtax.google_sheets_state");
      setFormat("google_sheets");
      if (denied || !code || !expected || state !== expected) {
        setError("Liên kết Google bị hủy hoặc phiên liên kết không hợp lệ.");
        return;
      }
      setGoogleBusy(true);
      apiRequest("/google-sheets/callback", {method: "POST", body: JSON.stringify({code, state})})
        .then(result => { setGoogle(result); setNotice("Đã liên kết Google. Bạn có thể xuất dữ liệu."); })
        .catch(err => setError(err.message))
        .finally(() => setGoogleBusy(false));
    }
  }, []);

  useEffect(() => {
    if (format !== "google_sheets" || googleBusy) return;
    let active = true;
    apiRequest("/google-sheets/connection").then(result => { if (active) setGoogle(result); })
      .catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [format, googleBusy]);

  async function connectGoogle() {
    setGoogleBusy(true); setError("");
    try {
      const result = await apiRequest("/google-sheets/connect", {method: "POST"});
      sessionStorage.setItem("thtax.google_sheets_state", result.state);
      window.location.assign(result.authorization_url);
    } catch (err) { setError(err.message); setGoogleBusy(false); }
  }

  async function disconnectGoogle() {
    if (!await confirmAction({title: "Ngắt liên kết Google", message: "Ngắt quyền xuất dữ liệu từ THTAX. Bảng đã tạo vẫn nằm trong Google Drive.", confirmText: "Ngắt liên kết"})) return;
    setGoogleBusy(true); setError("");
    try {
      await apiRequest("/google-sheets/connection", {method: "DELETE"});
      setGoogle(current => ({...current, linked: false, email: null})); setSpreadsheetId("");
    } catch (err) { setError(err.message); }
    finally { setGoogleBusy(false); }
  }

  const googleReady = format !== "google_sheets" || (google && (google.mode === "mock" || google.mode === "service_account" || (google.mode === "oauth" && google.linked)));


  useEffect(() => {
    let active = true;
    async function load() {
      setLoading(true); setError("");
      try {
        const result = await apiRequest("/submissions?limit=200&offset=0");
        const rows = result.items || [];
        const ids = [...new Set(rows.filter((item) => item.batch_id).map((item) => item.batch_id))];
        const stats = await Promise.all(ids.map(async (id) => {
          try { return [id, await apiRequest(`/batches/${encodeURIComponent(id)}/review-status`)]; }
          catch { return [id, null]; }
        }));
        if (active) { setSubmissions(rows); setBatchStats(Object.fromEntries(stats)); }
      } catch (err) { if (active) setError(err.message || "Không tải được danh sách Batch."); }
      finally { if (active) setLoading(false); }
    }
    load();
    return () => { active = false; };
  }, []);

  const batches = useMemo(() => {
    const byId = new Map();
    submissions.forEach((item) => {
      if (!item.batch_id) return;
      if (!byId.has(item.batch_id)) byId.set(item.batch_id, {
        id: item.batch_id, files: 0, client_id: null, engagement_id: null,
      });
      byId.get(item.batch_id).files += 1;
    });
    return [...byId.values()].map((batch) => {
      const stats = batchStats[batch.id];
      return { ...batch, client_id: stats?.client_id, engagement_id: stats?.engagement_id,
        approved: stats?.by_review_status?.[APPROVED] || 0,
        total: stats?.total ?? batch.files };
    }).sort((a, b) => b.id.localeCompare(a.id));
  }, [submissions, batchStats]);

  async function submitExport() {
    if (!batchId || busy || !googleReady) return;
    const confirmed = await confirmAction({
      title: "Xác nhận tạo Export Job",
      message: `Tạo tệp ${format.toUpperCase()} cho batch đã chọn?`,
      confirmText: "Tạo Export Job",
    });
    if (!confirmed) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const options = format === "google_sheets"
        ? { spreadsheetId: spreadsheetId.trim() || null, sheetName: sheetName.trim() || "approved_documents" }
        : {};
      const job = await createExport(batchId, format, options);
      setJobs((current) => [job, ...current.filter((item) => item.id !== job.id)]);
      if (job.status !== "completed") {
        const messages = {
          google_sheets_not_configured: "Google Sheets chưa được cấu hình.",
          google_oauth_not_linked: "Hãy liên kết tài khoản Google trước khi xuất.",
          google_oauth_reconnect_required: "Phiên Google hết hạn. Hãy bấm Liên kết lại.",
          google_sheets_reconciliation_failed: "Đối soát Google Sheets không khớp. Kiểm tra bảng trước khi thử lại.",
        };
        throw new Error(messages[job.error_message] || job.error_message || "Export chưa hoàn tất.");
      }
      const extra = job.format === "google_sheets" ? (job.mode === "mock" ? " Chế độ mô phỏng, không ghi Google Sheets thật." : " Đã đồng bộ lên Google Sheets.") : "";
      if (job.format === "google_sheets") setSheetHistory(current => [job, ...current]);
      setNotice(`Đã tạo Export Job. ${job.document_ids?.length || 0} chứng từ được đưa vào tệp.${extra}`);
    } catch (err) { setError(err.message || "Không thể tạo export."); }
    finally { setBusy(false); }
  }

  async function download(job) {
    try {
      const extension = job.format === "json" ? "json" : "csv";
      await downloadExport(job.id, `THTAX-${job.id}.${extension}`);
    } catch (err) { setError(err.message || "Không thể tải export."); }
  }

  useEffect(() => {
    let active = true;
    if (!batchId) { setJobs([]); return undefined; }
    setLoadingJobs(true);
    listExports(batchId).then((rows) => { if (active) setJobs(rows || []); })
      .catch((err) => { if (active) setError(err.message || "Không tải được lịch sử Export Job."); })
      .finally(() => { if (active) setLoadingJobs(false); });
    return () => { active = false; };
  }, [batchId]);

  useEffect(() => {
    let active = true;
    if (format === "google_sheets") listExports().then(rows => { if (active) setSheetHistory(current => [...new Map([...rows, ...current].map(job => [job.id, job])).values()]); })
      .catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, [format]);
  const visibleJobs = jobs.filter(job => matchesSearch(search, job.id, job.batch_id, job.format, job.status));
  const jobsPager = useTablePagination(visibleJobs, `${batchId}:${search}`);
  const selected = batches.find((item) => item.id === batchId);
  const availableSheets = [...new Map([...sheetHistory, ...jobs].filter(job => job.format === "google_sheets" && job.status === "completed" &&
    job.spreadsheet_id && job.client_id === selected?.client_id && job.engagement_id === selected?.engagement_id &&
    job.requested_by === me?.user_id && (google?.mode === "mock" ? job.mode === "mock" : job.mode === "live")).map(job => [job.spreadsheet_id, job])).values()];
  useEffect(() => { setSpreadsheetId(""); setSheetName("approved_documents"); }, [batchId]);
  return <section className="manager-approval">
    <div className="manager-approval-heading"><div><div className="eyebrow">APPROVED DATA EXPORT</div>
      <h1>Xuất dữ liệu đã phê duyệt</h1>
      <p className="muted">Requester chỉ xuất chứng từ đã được Engagement Manager phê duyệt. Giá trị xuất là giá trị hiệu lực sau chỉnh sửa của Reviewer.</p>
    </div><span className="tag">{me?.user_id}</span></div>
    <div className="notice">Tạo Export Job không chạy lại OCR. Backend kiểm tra quyền theo Engagement và chỉ nhận chứng từ có trạng thái APPROVED.</div>
    {error && <div className="notice error" role="alert">{error}</div>}
    {notice && <div className="notice success" role="status">{notice}</div>}
    <div className="panel">
      <h2>Tạo Export Job</h2>
      {loading ? <p className="empty">Đang tải Batch...</p> : !batches.length ? <p className="empty">Chưa có Batch trong phạm vi tài khoản.</p> : <>
        <div className="manager-approval-filters">
          <label><span>Batch<span className="required-marker"> (*)</span></span><select value={batchId} required onChange={(event) => setBatchId(event.target.value)}>
            <option value="">Chọn Batch</option>{batches.map((item) => <option key={item.id} value={item.id}>
              {item.id} · {item.approved} chứng từ đã duyệt
            </option>)}
          </select></label>
          <label>Định dạng<select value={format} onChange={(event) => setFormat(event.target.value)}>
            <option value="csv">CSV (Excel)</option>
            <option value="json">JSON (có provenance)</option>
            <option value="google_sheets">Google Sheets (đồng bộ trực tiếp)</option>
          </select></label>
          {format === "google_sheets" && <>
            <label>Google Sheets<select aria-label="Google Sheets" value={spreadsheetId} onChange={event => {
                const id = event.target.value; setSpreadsheetId(id);
                setSheetName(availableSheets.find(job => job.spreadsheet_id === id)?.sheet_name || "approved_documents");
              }}>
                <option value="">Tạo bảng mới</option>
                {availableSheets.map(job => <option key={job.spreadsheet_id} value={job.spreadsheet_id}>
                  Ghi tiếp bảng {job.spreadsheet_id.slice(-12)} {job.mode === "mock" ? "(mô phỏng)" : ""}
                </option>)}
              </select></label>
            <label>Tên tab<input value={sheetName} disabled={!!spreadsheetId} maxLength={100} onChange={event => setSheetName(event.target.value)} /></label>
          </>}
        </div>
        {format === "google_sheets" && <div className="notice">
          {!google ? "Đang kiểm tra kết nối Google..." :
            google.mode === "unconfigured" ? "Google Sheets chưa được cấu hình OAuth. Hãy liên hệ quản trị viên." :
            google.mode === "mock" ? "Chế độ mô phỏng: không tạo Google Sheet thật." :
            google.mode === "service_account" ? "Kết nối bằng tài khoản dịch vụ đã cấu hình." :
            <>
              <p>{google.linked ? `Đã liên kết: ${google.email}` : "Liên kết Google để tạo bảng trong Drive của bạn."}</p>
              <button type="button" className="secondary" disabled={googleBusy} onClick={connectGoogle}>{google.linked ? "Liên kết lại" : "Liên kết Google"}</button>
              {google.linked && <button type="button" className="secondary" disabled={googleBusy} onClick={disconnectGoogle}>Ngắt liên kết</button>}
            </>
          }
        </div>}
        {selected && <p className="muted">Client: {selected.client_id || "—"} · Engagement: {selected.engagement_id || "—"} · Đã duyệt: {selected.approved}/{selected.total}</p>}
        <button type="button" disabled={!selected || !selected.approved || busy || googleBusy || !googleReady} onClick={submitExport}>
          {busy ? "Đang tạo..." : "Tạo Export Job"}
        </button>
      </>}
    </div>
    <div className="panel"><h2>Lịch sử xuất dữ liệu</h2>
      <SearchForm value={search} onSearch={setSearch} disabled={loadingJobs || !batchId} label="Tìm lịch sử xuất" placeholder="Mã lượt xuất, định dạng, trạng thái…" scope="Tìm trong batch được chọn." />
      {loadingJobs ? <p className="empty">Đang tải lịch sử Export...</p> : !visibleJobs.length ? <p className="empty">Không có lượt xuất phù hợp.</p> :
        <div className="manager-approval-table-wrap"><table className="manager-approval-table ux-card-table" role="table">
          <thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Export ID</th><th role="columnheader" scope="col">Batch</th><th role="columnheader" scope="col">Định dạng</th><th role="columnheader" scope="col">Trạng thái</th><th role="columnheader" scope="col">Số chứng từ</th><th role="columnheader" scope="col">SHA-256</th><th role="columnheader" scope="col"></th></tr></thead>
          <tbody role="rowgroup">{jobsPager.items.map((job) => <tr role="row" key={job.id}><td role="cell" data-label="Export ID"><ExpandableText>{job.id}</ExpandableText></td><td role="cell" data-label="Batch"><ExpandableText>{job.batch_id}</ExpandableText></td><td role="cell" data-label="Định dạng">{job.format}</td>
            <td role="cell" data-label="Trạng thái">{job.status}</td><td role="cell" data-label="Số chứng từ">{job.document_ids?.length || 0}</td><td role="cell" data-label="SHA-256"><code><ExpandableText>{job.checksum || "—"}</ExpandableText></code></td>
            <td role="cell" data-label="Thao tác">{job.status === "completed" && (job.format === "google_sheets" ? (
                job.mode === "mock" ? <span>Mô phỏng</span> : job.target_url ? <a className="button secondary" href={job.target_url} target="_blank" rel="noreferrer">Mở Google Sheet</a> : null
              ) : <button className="secondary" type="button" onClick={() => download(job)}>Tải xuống</button>)}
              {job.reconciliation && <small>{job.reconciliation.written_count}/{job.reconciliation.expected_count} đã đối soát</small>}</td>
          </tr>)}</tbody></table></div>}
      {!loadingJobs && <TablePagination total={jobsPager.total} offset={jobsPager.offset} limit={jobsPager.limit}
        onPageChange={jobsPager.setOffset} onPageSizeChange={jobsPager.setLimit} />}
    </div>
  </section>;
}
