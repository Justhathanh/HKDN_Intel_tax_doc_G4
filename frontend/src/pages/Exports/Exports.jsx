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
  const [jobs, setJobs] = useState([]);
  const [search, setSearch] = useState("");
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
    const confirmed = await confirmAction({
      title: "Xác nhận tạo Export Job",
      message: `Tạo tệp ${format.toUpperCase()} cho batch đã chọn?`,
      confirmText: "Tạo Export Job",
    });
    if (!confirmed) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const job = await createExport(batchId, format);
      setJobs((current) => [job, ...current.filter((item) => item.id !== job.id)]);
      if (job.status !== "completed") throw new Error(job.error_message || "Export chưa hoàn tất.");
      setNotice(`Đã tạo Export Job. ${job.document_ids?.length || 0} chứng từ được đưa vào tệp.`);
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

  const visibleJobs = jobs.filter(job => matchesSearch(search, job.id, job.batch_id, job.format, job.status));
  const jobsPager = useTablePagination(visibleJobs, `${batchId}:${search}`);
  const selected = batches.find((item) => item.id === batchId);
  return <section className="manager-approval">
    <div className="manager-approval-heading"><div>
      <h1>Xuất dữ liệu đã phê duyệt</h1>
      <p className="muted">Requester chỉ xuất chứng từ đã được Engagement Manager phê duyệt. Giá trị xuất là giá trị hiệu lực sau chỉnh sửa của Reviewer.</p>
    </div><span className="tag">{me?.user_id}</span></div>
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
            <option value="csv">CSV (Excel)</option><option value="json">JSON (có provenance)</option>
          </select></label>
        </div>
        {selected && <p className="muted">Client: {selected.client_id || "—"} · Engagement: {selected.engagement_id || "—"} · Đã duyệt: {selected.approved}/{selected.total}</p>}
        <button type="button" disabled={!selected || !selected.approved || busy} onClick={submitExport}>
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
            <td role="cell" data-label="Thao tác">{job.status === "completed" && <button className="secondary" type="button" onClick={() => download(job)}>Tải xuống</button>}</td>
          </tr>)}</tbody></table></div>}
      {!loadingJobs && <TablePagination total={jobsPager.total} offset={jobsPager.offset} limit={jobsPager.limit}
        onPageChange={jobsPager.setOffset} onPageSizeChange={jobsPager.setLimit} />}
    </div>
  </section>;
}
