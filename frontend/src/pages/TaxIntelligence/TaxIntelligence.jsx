import React, { useEffect, useMemo, useState } from "react";
import { apiRequest } from "../../services/api";
import TablePagination, { useTablePagination } from "../../components/TablePagination";
import { useConfirm } from "../../components/ConfirmationProvider";
import ExpandableText from "../../components/ExpandableText";
import "../../styles/taxIntelligence.css";

function monthNow() {
  return new Date().toISOString().slice(0, 7);
}

function periodEnd(value) {
  const [year, month] = value.split("-").map(Number);
  return `${year}-${String(month).padStart(2, "0")}-${new Date(year, month, 0).getDate()}`;
}

function displayDate(value) {
  if (!value) return "—";
  return new Date(value).toLocaleString("vi-VN");
}

function numberText(value) {
  return new Intl.NumberFormat("vi-VN").format(Number(value || 0));
}

function moneyText(value) {
  if (value === null || value === undefined || value === "") return "—";
  return new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 2 }).format(Number(value));
}

function saveJsonFile(data, fileName) {
  const file = new Blob([JSON.stringify(data, null, 2)], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.click();
  URL.revokeObjectURL(url);
}

export default function TaxIntelligence({ me }) {
  const confirmAction = useConfirm();
  const [batches, setBatches] = useState([]);
  const [batchId, setBatchId] = useState("");
  const [period, setPeriod] = useState(monthNow());
  const [ledgerFile, setLedgerFile] = useState(null);
  const [reports, setReports] = useState([]);
  const [report, setReport] = useState(null);
  const [rules, setRules] = useState(null);
  const [ruleVersion, setRuleVersion] = useState("");
  const [ruleDate, setRuleDate] = useState(monthNow() + "-01");
  const [ruleUrl, setRuleUrl] = useState("");
  const [ruleNote, setRuleNote] = useState("");
  const [threshold, setThreshold] = useState("0.75");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const isAdmin = me?.system_roles?.includes("administrator");
  const visibleFindings = useMemo(() => report?.findings || [], [report]);
  const queue = useMemo(() => report?.priority_queue || [], [report]);
  const chains = useMemo(() => report?.invoice_chains || [], [report]);
  const reportsPager = useTablePagination(reports, batchId);
  const queuePager = useTablePagination(queue, report?.id);
  const findingsPager = useTablePagination(visibleFindings, report?.id);
  const chainsPager = useTablePagination(chains, report?.id);

  async function loadRules() {
    try {
      const result = await apiRequest(`/tax-intelligence/rule-versions?as_of=${encodeURIComponent(periodEnd(period))}`);
      setRules(result);
      setThreshold(String(result.active?.settings?.low_confidence_threshold ?? 0.75));
    } catch (err) {
      setError(err.message || "Không tải được phiên bản quy tắc.");
    }
  }

  async function loadReports(selectedBatch = batchId) {
    if (!selectedBatch) {
      setReports([]);
      return;
    }
    try {
      const reports = [];
      let offset = 0;
      let page = [];
      do {
        page = await apiRequest(`/tax-intelligence/reconciliations?batch_id=${encodeURIComponent(selectedBatch)}&limit=200&offset=${offset}`);
        reports.push(...page);
        offset += page.length;
      } while (page.length === 200);
      setReports(reports);
    } catch (err) {
      setError(err.message || "Không tải được lịch sử đối soát.");
    }
  }

  useEffect(() => {
    let active = true;
    async function load() {
      setLoading(true);
      setError("");
      try {
        const [scopeRows, ruleRows] = await Promise.all([
          apiRequest("/tax-intelligence/scopes"),
          apiRequest(`/tax-intelligence/rule-versions?as_of=${encodeURIComponent(periodEnd(period))}`),
        ]);
        if (!active) return;
        const nextBatches = scopeRows || [];
        setBatches(nextBatches);
        setRules(ruleRows);
        setThreshold(String(ruleRows.active?.settings?.low_confidence_threshold ?? 0.75));
        if (nextBatches.length) {
          setBatchId((current) => current || nextBatches[0].id);
        }
      } catch (err) {
        if (active) setError(err.message || "Không tải được dữ liệu đối soát.");
      } finally {
        if (active) setLoading(false);
      }
    }
    load();
    return () => { active = false; };
  }, []);

  useEffect(() => {
    loadReports(batchId);
  }, [batchId]);

  useEffect(() => {
    loadRules();
  }, [period]);

  async function runReconciliation(event) {
    event.preventDefault();
    if (!batchId || !ledgerFile || busy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận chạy đối soát",
      message: `Đối soát bảng kê ${ledgerFile.name} với batch đã chọn cho kỳ ${period}?`,
      confirmText: "Chạy đối soát",
    });
    if (!confirmed) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const form = new FormData();
      form.append("batch_id", batchId);
      form.append("period", period);
      form.append("ledger_file", ledgerFile);
      const result = await apiRequest("/tax-intelligence/reconciliations", { method: "POST", body: form });
      setReport(result);
      setReports((current) => [result, ...current.filter((item) => item.id !== result.id)]);
      setNotice(`Đã đối soát ${numberText(result.summary?.ledger_rows)} dòng bảng kê, tìm thấy ${numberText(result.summary?.findings)} ngoại lệ.`);
    } catch (err) {
      setError(err.message || "Không thể chạy đối soát.");
    } finally {
      setBusy(false);
    }
  }

  async function openReport(id) {
    setError("");
    try {
      setReport(await apiRequest(`/tax-intelligence/reconciliations/${encodeURIComponent(id)}`));
    } catch (err) {
      setError(err.message || "Không mở được báo cáo đối soát.");
    }
  }

  async function downloadEvidence() {
    if (!report?.id || busy) return;
    setBusy(true);
    setError("");
    try {
      const pack = await apiRequest(`/tax-intelligence/reconciliations/${encodeURIComponent(report.id)}/evidence`);
      saveJsonFile(pack, `THTax-bang-chung-${report.period}-${report.id.slice(0, 8)}.json`);
      setNotice("Đã tải gói bằng chứng JSON. Tệp gốc được tham chiếu bằng mã băm và có thể tải trong hồ sơ.");
    } catch (err) {
      setError(err.message || "Không tải được gói bằng chứng.");
    } finally {
      setBusy(false);
    }
  }

  async function createRule(event) {
    event.preventDefault();
    if (!isAdmin || busy) return;
    const confirmed = await confirmAction({
      title: "Xác nhận thêm phiên bản quy tắc",
      message: `Thêm phiên bản ${ruleVersion} có hiệu lực từ ${ruleDate}?`,
      confirmText: "Thêm phiên bản",
    });
    if (!confirmed) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await apiRequest("/tax-intelligence/rule-versions", {
        method: "POST",
        body: JSON.stringify({
          version: ruleVersion,
          effective_from: ruleDate,
          source_url: ruleUrl,
          note: ruleNote,
          settings: {
            low_confidence_threshold: Number(threshold),
            check_duplicates: true,
            check_validation: true,
            check_invoice_chain: true,
          },
        }),
      });
      setNotice("Đã lưu phiên bản quy tắc. Phiên bản mới áp dụng theo ngày hiệu lực đã chọn.");
      setRuleVersion("");
      setRuleUrl("");
      setRuleNote("");
      await loadRules();
    } catch (err) {
      setError(err.message || "Không lưu được phiên bản quy tắc.");
    } finally {
      setBusy(false);
    }
  }

  const selectedBatch = batches.find((item) => item.id === batchId);
  return (
    <section className="tax-intelligence">
      <div className="tax-intelligence-heading">
        <div>
          <h1>Đối soát & bằng chứng</h1>
          <p>So sánh bảng kê với chứng từ đã tiếp nhận, lần theo hóa đơn liên quan và ưu tiên hồ sơ cần người xem.</p>
        </div>
        <span className="tag">Hỗ trợ rà soát nội bộ</span>
      </div>

      <div className="tax-intelligence-notice">
        Tín hiệu đối soát không xác nhận tính hợp pháp của hóa đơn và không thay thế kết luận của cơ quan thuế.
      </div>
      {error && <div className="notice error" role="alert">{error}</div>}
      {notice && <div className="notice success" role="status">{notice}</div>}

      <div className="tax-intelligence-grid">
        <form className="panel tax-intelligence-form" onSubmit={runReconciliation}>
          <h2>Đối soát một kỳ</h2>
          {loading ? <p className="empty">Đang tải lô hồ sơ...</p> : !batches.length ? (
            <p className="empty">Tài khoản chưa có lô hồ sơ trong phạm vi được phân quyền.</p>
          ) : <>
            <label>
              <span>Lô hồ sơ<span className="required-marker"> (*)</span></span>
              <select required value={batchId} onChange={(event) => { setBatchId(event.target.value); setReport(null); }}>
                {batches.map((item) => <option key={item.id} value={item.id}>{item.id} · {item.engagement_id}</option>)}
              </select>
            </label>
            <label>
              <span>Kỳ hóa đơn<span className="required-marker"> (*)</span></span>
              <input type="month" required value={period} onChange={(event) => setPeriod(event.target.value)} />
            </label>
            <label>
              <span>Bảng kê CSV<span className="required-marker"> (*)</span></span>
              <input type="file" accept=".csv,text/csv" required onChange={(event) => setLedgerFile(event.target.files?.[0] || null)} />
              <small>UTF-8; có thể dùng dấu phẩy hoặc chấm phẩy. Tối đa 5 MB, 5.000 dòng.</small>
            </label>
            {selectedBatch && <p className="muted">Khách hàng: {selectedBatch.client_id} · Lô: {selectedBatch.id}</p>}
            <button type="submit" disabled={busy || !ledgerFile}>{busy ? "Đang đối soát..." : "Chạy đối soát"}</button>
          </>}
        </form>

        <div className="panel tax-rule-panel">
          <h2>Quy tắc đang dùng</h2>
          {rules ? <>
            <div className="tax-rule-version">{rules.active.version}</div>
            <p>{rules.active.note}</p>
            <dl>
              <div><dt>Ngày áp dụng</dt><dd>{rules.active.effective_from || "Mặc định nội bộ"}</dd></div>
              <div><dt>Ngưỡng OCR thấp</dt><dd>{Math.round(Number(rules.active.settings.low_confidence_threshold) * 100)}%</dd></div>
              <div><dt>Phiên bản có hiệu lực</dt><dd>{rules.as_of}</dd></div>
            </dl>
            {rules.active.source_url && <a href={rules.active.source_url} target="_blank" rel="noreferrer">Mở nguồn tham chiếu ↗</a>}
          </> : <p className="empty">Đang tải quy tắc...</p>}
        </div>
      </div>

      <div className="panel">
        <div className="tax-panel-heading">
          <div><h2>Lịch sử đối soát</h2><p className="muted">Lưu báo cáo và phiên bản quy tắc đã dùng cho từng lần chạy.</p></div>
        </div>
        {reports.length ? <div className="tax-table-wrap"><table className="tax-table">
          <thead><tr><th>Kỳ</th><th>Báo cáo</th><th>Đối chiếu</th><th>Ngoại lệ</th><th>Quy tắc</th><th>Người chạy</th><th></th></tr></thead>
          <tbody>{reportsPager.items.map((item) => <tr key={item.id}>
            <td>{item.period}</td><td><code><ExpandableText>{item.id}</ExpandableText></code></td>
            <td>{numberText(item.summary?.matched_invoices)} khớp / {numberText(item.summary?.ledger_rows)} dòng</td>
            <td>{numberText(item.summary?.findings)}</td><td>{item.rule_version}</td>
            <td><ExpandableText>{item.requested_by}</ExpandableText><small>{displayDate(item.created_at)}</small></td>
            <td><button className="secondary" type="button" onClick={() => openReport(item.id)}>Mở</button></td>
          </tr>)}</tbody>
        </table></div> : <p className="empty">Chưa có báo cáo trong lô này.</p>}
        <TablePagination total={reportsPager.total} offset={reportsPager.offset} limit={reportsPager.limit}
          onPageChange={reportsPager.setOffset} onPageSizeChange={reportsPager.setLimit} />
      </div>

      {report && <div className="tax-report">
        <div className="tax-report-heading">
          <div><h2>Kết quả đối soát · {report.period}</h2><p className="muted">{report.notice}</p></div>
          <button type="button" onClick={downloadEvidence} disabled={busy}>Tải gói bằng chứng</button>
        </div>
        <div className="tax-stats">
          <div><span>Dòng bảng kê</span><strong>{numberText(report.summary?.ledger_rows)}</strong></div>
          <div><span>Hóa đơn hệ thống</span><strong>{numberText(report.summary?.system_invoices)}</strong></div>
          <div><span>Khớp tự động</span><strong>{numberText(report.summary?.matched_invoices)}</strong></div>
          <div><span>Hồ sơ ưu tiên cao</span><strong>{numberText(report.summary?.high_priority_documents)}</strong></div>
        </div>

        <div className="panel">
          <h3>Hàng đợi cần xem</h3>
          {queue.length ? <div className="tax-table-wrap"><table className="tax-table">
            <thead><tr><th>Mức ưu tiên</th><th>Điểm</th><th>Hóa đơn</th><th>Tài liệu</th><th>Lý do giải thích</th></tr></thead>
            <tbody>{queuePager.items.map((item) => <tr key={item.document_id}>
              <td><span className={`tax-priority ${item.score >= 60 ? "high" : "medium"}`}>{item.priority}</span></td>
              <td>{item.score}/100</td><td><ExpandableText>{item.invoice_number || "—"}</ExpandableText></td>
              <td><ExpandableText>{item.file_name}</ExpandableText><small><code>{item.document_id.slice(0, 8)}</code></small></td>
              <td><ExpandableText>{item.reasons.join(" · ")}</ExpandableText></td>
            </tr>)}</tbody>
          </table></div> : <p className="empty">Không có hồ sơ nào cần ưu tiên theo các quy tắc hiện tại.</p>}
          <TablePagination total={queuePager.total} offset={queuePager.offset} limit={queuePager.limit}
            onPageChange={queuePager.setOffset} onPageSizeChange={queuePager.setLimit} />
        </div>

        <div className="panel">
          <h3>Ngoại lệ đối soát</h3>
          {visibleFindings.length ? <div className="tax-table-wrap"><table className="tax-table">
            <thead><tr><th>Tín hiệu</th><th>Hồ sơ / dòng CSV</th><th>Thông tin</th><th>Giải thích</th></tr></thead>
            <tbody>{findingsPager.items.map((item, index) => <tr key={`${item.code}-${item.document_id || item.ledger_row}-${findingsPager.offset + index}`}>
              <td><strong><ExpandableText>{item.label}</ExpandableText></strong><small>{item.risk_points} điểm</small></td>
              <td>{item.document_id ? <code>{item.document_id.slice(0, 8)}</code> : `Dòng ${item.ledger_row || "—"}`}</td>
              <td><ExpandableText>{item.field_name || item.code}</ExpandableText>{item.expected !== null && <small>Bảng kê: {moneyText(item.expected)} · Hồ sơ: {moneyText(item.actual)}</small>}</td>
              <td><ExpandableText>{item.explanation}</ExpandableText></td>
            </tr>)}</tbody>
          </table></div> : <p className="empty">Không tìm thấy ngoại lệ.</p>}
          <TablePagination total={findingsPager.total} offset={findingsPager.offset} limit={findingsPager.limit}
            onPageChange={findingsPager.setOffset} onPageSizeChange={findingsPager.setLimit} />
        </div>

        <div className="panel">
          <h3>Chuỗi hóa đơn liên quan</h3>
          {chains.length ? <div className="tax-table-wrap"><table className="tax-table">
            <thead><tr><th>Hóa đơn liên quan</th><th>Tham chiếu đến</th><th>Quan hệ</th></tr></thead>
            <tbody>{chainsPager.items.map((item, index) => <tr key={`${item.from_document_id}-${item.to_document_id}-${chainsPager.offset + index}`}>
              <td><ExpandableText>{item.from_invoice_number || item.from_document_id}</ExpandableText></td>
              <td><ExpandableText>{item.to_invoice_number}</ExpandableText><small><code>{item.to_document_id.slice(0, 8)}</code></small></td>
              <td>{item.relation}</td>
            </tr>)}</tbody>
          </table></div> : <p className="empty">Chưa tìm thấy liên kết hóa đơn điều chỉnh, thay thế hoặc tham chiếu trong phạm vi lô này.</p>}
          <TablePagination total={chainsPager.total} offset={chainsPager.offset} limit={chainsPager.limit}
            onPageChange={chainsPager.setOffset} onPageSizeChange={chainsPager.setLimit} />
        </div>
      </div>}

      {isAdmin && <form className="panel tax-rule-form" onSubmit={createRule}>
        <h2>Thêm phiên bản quy tắc</h2>
        <p className="muted">Chỉ quản trị viên được thêm. Nguồn tham khảo phải dùng HTTPS; đây là cấu hình kiểm tra nội bộ, không phải văn bản pháp lý tự động.</p>
        <div className="tax-rule-fields">
          <label><span>Mã phiên bản<span className="required-marker"> (*)</span></span><input required maxLength={64} value={ruleVersion} onChange={(event) => setRuleVersion(event.target.value)} placeholder="vd: noi-bo-2027-01" /></label>
          <label><span>Ngày hiệu lực<span className="required-marker"> (*)</span></span><input required type="date" value={ruleDate} onChange={(event) => setRuleDate(event.target.value)} /></label>
          <label><span>Ngưỡng độ tin cậy<span className="required-marker"> (*)</span></span><input required type="number" min="0" max="1" step="0.01" value={threshold} onChange={(event) => setThreshold(event.target.value)} /></label>
          <label className="wide"><span>Đường dẫn nguồn HTTPS<span className="required-marker"> (*)</span></span><input required type="url" value={ruleUrl} onChange={(event) => setRuleUrl(event.target.value)} placeholder="https://..." /></label>
          <label className="wide"><span>Ghi chú phiên bản<span className="required-marker"> (*)</span></span><textarea required maxLength={2000} value={ruleNote} onChange={(event) => setRuleNote(event.target.value)} /></label>
        </div>
        <button type="submit" disabled={busy}>{busy ? "Đang lưu..." : "Lưu phiên bản"}</button>
      </form>}
    </section>
  );
}
