import React, { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import SearchForm from "../../components/SearchForm";
import { matchesSearch } from "../../components/search.js";
import TablePagination, { useTablePagination } from "../../components/TablePagination";
import { useConfirm } from "../../components/ConfirmationProvider";
import ExpandableText from "../../components/ExpandableText";
import { createClient, listClients } from "../../services/clientService";

const TAX_ID_PATTERN = /^\d{10}(?:-\d{3})?$/;
const validateTaxId = (value) => {
  const taxId = value.trim();
  if (!TAX_ID_PATTERN.test(taxId)) return "MST phải gồm 10 chữ số hoặc 10 chữ số-3 chữ số.";
  if (taxId.includes("-") && taxId.split("-")[1] === "000") return "Mã đơn vị phụ thuộc phải từ 001 đến 999.";
  return "";
};

export default function Clients({ me }) {
  const confirmAction = useConfirm();
  const [searchParams] = useSearchParams();
  const [clients, setClients] = useState([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ name: "", tax_id: "" });
  const [formError, setFormError] = useState("");
  const canCreate = (me?.system_permissions || []).includes("client.create");
  const requestedClientId = searchParams.get("client_id");

  useEffect(() => {
    const requestedSearch = searchParams.get("search")?.trim();
    if (requestedSearch) setSearch(requestedSearch);
  }, [searchParams]);

async function submitCreate(event) {
    event.preventDefault();
    const taxError = validateTaxId(form.tax_id);
    if (!form.name.trim()) { setFormError("Vui lòng nhập tên khách hàng."); return; }
    if (taxError) { setFormError(taxError); return; }
    const confirmed = await confirmAction({
      title: "Xác nhận thêm khách hàng",
      message: `Bạn có muốn thêm khách hàng ${form.name.trim()} không?`,
      confirmText: "Thêm khách hàng",
    });
    if (!confirmed) return;
    setCreating(true); setFormError(""); setNotice(""); setError("");
    try {
      await createClient(form);
      const refreshed = await listClients();
      setClients(Array.isArray(refreshed) ? refreshed : []);
      setForm({ name: "", tax_id: "" });
      setShowCreate(false);
      setNotice("Đã thêm khách hàng.");
    } catch (err) {
      setFormError(err.message || "Không thể tạo khách hàng.");
    } finally { setCreating(false); }
  }

  useEffect(() => {
    let active = true;
    listClients()
      .then((data) => { if (active) setClients(Array.isArray(data) ? data : []); })
      .catch((err) => { if (active) setError(err.message || "Không tải được khách hàng."); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  const filtered = useMemo(() => clients.filter(client => matchesSearch(search, client.name, client.tax_id, client.id)), [clients, search]);
  const pager = useTablePagination(filtered, search);

  useEffect(() => {
    if (!requestedClientId || loading) return;
    const timer = window.setTimeout(() => {
      const row = document.querySelector(`[data-client-id="${CSS.escape(requestedClientId)}"]`);
      if (!row) return;
      row.scrollIntoView({ behavior: "smooth", block: "center" });
      row.classList.add("ai-target-row");
      window.setTimeout(() => row.classList.remove("ai-target-row"), 3000);
    }, 50);
    return () => window.clearTimeout(timer);
  }, [requestedClientId, loading, search, pager.items]);

  return (
    <section>
      <div className="enterprise-heading">
        <div>

          <h1>Quản lý khách hàng</h1>
          <p className="muted">Danh sách khách hàng trong phạm vi tài khoản được cấp quyền.</p>
</div>
        {canCreate && <button type="button" onClick={() => { setShowCreate(v => !v); setFormError(""); }}>
          {showCreate ? "Đóng biểu mẫu" : "Thêm khách hàng"}
        </button>}
      </div>

      {notice && <div className="notice success" role="status">{notice}</div>}
      {showCreate && canCreate && <div className="panel">
        <h2>Thêm khách hàng</h2>
        <form className="client-create-form" onSubmit={submitCreate}>
          <label><span>Tên khách hàng<span className="required-marker"> (*)</span></span><input required maxLength={255} value={form.name}
            onChange={e => setForm({ ...form, name: e.target.value })} /></label>
          <label><span>Mã số thuế<span className="required-marker"> (*)</span></span><input required inputMode="numeric" maxLength={14}
            placeholder="0312345678 hoặc 0312345678-001" value={form.tax_id}
            aria-invalid={Boolean(validateTaxId(form.tax_id) && form.tax_id)}
            onChange={e => setForm({ ...form, tax_id: e.target.value })} /></label>
          {form.tax_id && <p className={validateTaxId(form.tax_id) ? "notice error" : "muted"}>
            {validateTaxId(form.tax_id) || "Định dạng MST hợp lệ."}
          </p>}
          {formError && <div className="notice error" role="alert">{formError}</div>}
          <button type="submit" disabled={creating || loading}>Lưu khách hàng</button>
        </form>
      </div>}

      <div className="client-stats">
        <div className="client-stat">
          <span>Tổng khách hàng được phép truy cập</span>
          <strong>{loading ? "—" : clients.length}</strong>
        </div>
        <div className="client-stat">
          <span>Engagement được phân công</span>
          <strong>{loading ? "—" : clients.reduce((sum, item) => sum + (item.engagements?.length || 0), 0)}</strong>
        </div>
        <div className="client-stat">
          <span>Khách hàng có Engagement</span>
          <strong>{loading ? "—" : clients.filter(client => client.engagements?.length).length}</strong>
        </div>
      </div>

      <div className="panel">
        <div className="client-toolbar">
          <h2>Danh sách khách hàng</h2>
          <SearchForm value={search} onSearch={setSearch} disabled={loading}
            label="Tìm khách hàng" placeholder="Tên công ty, mã số thuế…" />
        </div>

        {loading && <p className="empty">Đang tải khách hàng…</p>}
        {error && <div className="notice" role="alert">{error}</div>}
        {!loading && !error && (
          <div className="client-table-wrapper">
            <table className="client-table ux-card-table" role="table">
              <thead role="rowgroup">
                <tr role="row">
                  <th role="columnheader" scope="col">STT</th>
                  <th role="columnheader" scope="col">Khách hàng</th>
                  <th role="columnheader" scope="col">Mã số thuế</th>
                  <th role="columnheader" scope="col">Engagement</th>
                  <th role="columnheader" scope="col">Vai trò được cấp</th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                {pager.items.map((client, index) => (
                  <tr role="row" key={client.id} data-client-id={client.id}>
                    <td role="cell" data-label="STT">{pager.offset + index + 1}</td>
                    <td role="cell" data-label="Khách hàng"><strong><ExpandableText>{client.name}</ExpandableText></strong></td>
                    <td role="cell" data-label="Mã số thuế">{client.tax_id}</td>
                    <td role="cell" data-label="Engagement">
                      {client.engagements?.length
                        ? <ExpandableText>{client.engagements.map((item) => item.engagement_id).join(", ")}</ExpandableText>
                        : "Chưa có phân công"}
                    </td>
                    <td role="cell" data-label="Vai trò được cấp">
                      {client.engagements?.length
                        ? <ExpandableText>{[...new Set(client.engagements.flatMap((item) => item.my_roles || []))].join(", ")}</ExpandableText>
                        : "—"}
                    </td>
                  </tr>
                ))}
                {filtered.length === 0 && (
                  <tr role="row"><td role="cell" colSpan={5} className="empty">Không tìm thấy khách hàng phù hợp.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
        {!loading && !error && <TablePagination
          total={pager.total}
          offset={pager.offset}
          limit={pager.limit}
          onPageChange={pager.setOffset}
          onPageSizeChange={pager.setLimit}
        />}
      </div>
    </section>
  );
}
