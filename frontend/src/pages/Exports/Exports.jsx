import React, { useEffect, useMemo, useState } from "react";
import { apiRequest } from "../../services/api";
import { createExport, downloadExport, listExports } from "../../services/exportService";
import "../../styles/managerApproval.css";

const APPROVED = "APPROVED";

export default function Exports({ me }) {
  const [submissions, setSubmissions] = useState([]);
  const [batchStats, setBatchStats] = useState({});
  const [batchId, setBatchId] = useState("");
  const [format, setFormat] = useState("csv");
  const [spreadsheetId, setSpreadsheetId] = useState("");
  const [sheetName, setSheetName] = useState("approved_documents");
  const [jobs, setJobs] = useState([]);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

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
    if (!batchId || busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const options = format === "google_sheets"
        ? { spreadsheetId: spreadsheetId.trim() || null, sheetName: sheetName.trim() || "approved_documents" }
        : {};
      const job = await createExport(batchId, format, options);
      setJobs((current) => [job, ...current.filter((item) => item.id !== job.id)]);
      if (job.status !== "completed") throw new Error(job.error_message || "Export chưa hoàn tất.");
      const extra = job.format === "google_sheets" && job.target_url
        ? ` Đã đồng bộ lên Google Sheets.`
        : "";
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

  const selected = batches.find((item) => item.id === batchId);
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
          <label>Batch<select value={batchId} onChange={(event) => setBatchId(event.target.value)}>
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
            <label>Spreadsheet ID (bỏ trống = tạo mới)
              <input
                type="text"
                placeholder="VD: 1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"
                value={spreadsheetId}
                onChange={(event) => setSpreadsheetId(event.target.value)}
              />
            </label>
            <label>Tên tab (Sheet name)
              <input
                type="text"
                placeholder="approved_documents"
                value={sheetName}
                onChange={(event) => setSheetName(event.target.value)}
              />
            </label>
          </>}
        </div>
        {selected && <p className="muted">Client: {selected.client_id || "—"} · Engagement: {selected.engagement_id || "—"} · Đã duyệt: {selected.approved}/{selected.total}</p>}
        <button type="button" disabled={!selected || !selected.approved || busy} onClick={submitExport}>
          {busy ? "Đang tạo..." : "Tạo Export Job"}
        </button>
      </>}
    </div>
    <div className="panel"><h2>Lịch sử Export Job</h2>
      {loadingJobs ? <p className="empty">Đang tải lịch sử Export...</p> : !jobs.length ? <p className="empty">Batch này chưa có Export Job.</p> :
        <div className="manager-approval-table-wrap"><table className="manager-approval-table">
          <thead><tr><th>Export ID</th><th>Batch</th><th>Định dạng</th><th>Trạng thái</th><th>Số chứng từ</th><th>SHA-256</th><th></th></tr></thead>
          <tbody>{jobs.map((job) => <tr key={job.id}><td>{job.id}</td><td>{job.batch_id}</td><td>{job.format}</td>
            <td>{job.status}</td><td>{job.document_ids?.length || 0}</td><td><code>{job.checksum || "—"}</code></td>
            <td>
              {job.status === "completed" && job.format === "google_sheets" && job.target_url ? (
                <a className="button secondary" href={job.target_url} target="_blank" rel="noreferrer">Mở Google Sheet</a>
              ) : job.status === "completed" ? (
                <button className="secondary" type="button" onClick={() => download(job)}>Tải xuống</button>
              ) : null}
            </td>
          </tr>)}</tbody></table></div>}
    </div>
  </section>;
}
