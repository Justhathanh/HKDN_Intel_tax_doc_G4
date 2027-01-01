import React, { useEffect, useState } from "react";
import { apiRequest } from "../../services/api";
import TablePagination, { useTablePagination } from "../../components/TablePagination";
import { useConfirm } from "../../components/ConfirmationProvider";
import ExpandableText from "../../components/ExpandableText";

const LABELS = {
  max_attempts: "So lan thu xu ly toi da",
  ocr_timeout_seconds: "Thoi gian OCR moi trang (giay)",
  ocr_max_document_seconds: "Thoi gian OCR moi chung tu (giay)",
  ocr_low_confidence_threshold: "Nguong tin cay OCR thap",
  ocr_critical_field_threshold: "Nguong tin cay truong quan trong",
  ocr_other_field_threshold: "Nguong tin cay truong khac",
};

export default function AdminSettings() {
  const confirmAction = useConfirm();
  const [data, setData] = useState(null);
  const [audit, setAudit] = useState([]);
  const [values, setValues] = useState({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(null);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const auditPager = useTablePagination(audit, audit.length);

  async function load() {
    setLoading(true);
    setError("");

    try {
      const [settings, history] = await Promise.all([
        apiRequest("/admin/settings"),
        apiRequest("/admin/settings/audit"),
      ]);

      setData(settings);
      setAudit(Array.isArray(history) ? history : []);

      setValues(Object.fromEntries(
        settings.settings.map(item => [item.key, item.value])
      ));
    } catch (err) {
      setError(err.message || "Cannot load settings");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  async function save(item) {
    if (!item.editable || !data.runtime_integration) return;

    setError("");
    setMessage("");

    const raw = values[item.key];

    if (String(raw).trim() === "") {
      setError("Value is required");
      return;
    }

    const value = Number(raw);

    if (
      !Number.isFinite(value) ||
      value < item.min ||
      value > item.max ||
      (item.type === "integer" && !Number.isInteger(value))
    ) {
      setError("Invalid configuration value");
      return;
    }

    const confirmed = await confirmAction({
      title: "Xác nhận cập nhật cấu hình",
      message: `Lưu giá trị ${raw} cho cấu hình "${LABELS[item.key] || item.key}"?`,
      confirmText: "Lưu cấu hình",
    });
    if (!confirmed) return;

    setSaving(item.key);

    try {
      await apiRequest(`/admin/settings/${item.key}`, {
        method: "PATCH",
        body: JSON.stringify({ value }),
      });

      await load();
      setMessage("Configuration saved successfully");
    } catch (err) {
      setError(err.message || "Cannot save configuration");
    } finally {
      setSaving(null);
    }
  }

  return (
    <section className="panel" style={{ marginTop: 24 }}>
      <div className="toolbar">
        <h2>C&#7845;u h&#236;nh h&#7879; th&#7889;ng</h2>
        <button
          className="secondary"
          onClick={load}
          disabled={loading || saving !== null}
        >
          L&#224;m m&#7899;i
        </button>
      </div>

      {loading && <p>Loading configuration...</p>}
      {error && <div role="alert">{error}</div>}
      {message && <div className="notice">{message}</div>}

      {data && (
        <>
          {data.approval_required && (
            <div className="notice">
              Configuration changes require PO approval.
            </div>
          )}

          {!data.runtime_integration && (
            <div className="notice">
              Proposed values only. Runtime integration is pending.
            </div>
          )}

          <div style={{ overflowX: "auto" }}>
            <table className="thtax-table">
              <thead>
                <tr>
                  <th>Configuration</th>
                  <th>Value</th>
                  <th>Default</th>
                  <th>Allowed range</th>
                  <th>Status</th>
                  <th>Action</th>
                </tr>
              </thead>

              <tbody>
                {data.settings.map(item => {
                  const editable =
                    item.editable && data.runtime_integration;

                  return (
                    <tr key={item.key}>
                      <td>
                        <strong>{LABELS[item.key] || item.key}{editable && <span className="required-marker"> (*)</span>}</strong>
                        <div><small>{item.key}</small></div>
                      </td>

                      <td>
                        <input
                          type="number"
                          required={editable}
                          min={item.min}
                          max={item.max}
                          step={item.type === "integer" ? 1 : "any"}
                          value={values[item.key] ?? ""}
                          disabled={!editable || saving !== null}
                          onChange={event =>
                            setValues(previous => ({
                              ...previous,
                              [item.key]: event.target.value,
                            }))
                          }
                          style={{ width: 90 }}
                        />
                      </td>

                      <td>{item.default}</td>
                      <td>{item.min} - {item.max}</td>
                      <td>{editable ? "Editable" : "Locked"}</td>

                      <td>
                        <button
                          className="secondary"
                          disabled={
                            !editable ||
                            loading ||
                            saving !== null ||
                            Number(values[item.key]) === item.value
                          }
                          onClick={() => save(item)}
                        >
                          Save
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <h3 style={{ marginTop: 24 }}>
            Configuration Audit Log
          </h3>

          {audit.length === 0 ? (
            <p>No configuration changes recorded.</p>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="thtax-table">
                <thead>
                  <tr>
                    <th>Configuration</th>
                    <th>Old value</th>
                    <th>New value</th>
                    <th>Actor</th>
                    <th>Changed at</th>
                    <th>Correlation ID</th>
                  </tr>
                </thead>

                <tbody>
                  {auditPager.items.map(item => (
                    <tr key={item.correlation_id}>
                      <td><ExpandableText>{item.key}</ExpandableText></td>
                      <td><ExpandableText>{String(item.old_value)}</ExpandableText></td>
                      <td><ExpandableText>{String(item.new_value)}</ExpandableText></td>
                      <td><ExpandableText>{item.actor}</ExpandableText></td>
                      <td>
                        {new Date(item.created_at).toLocaleString()}
                      </td>
                      <td><ExpandableText>{item.correlation_id}</ExpandableText></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {audit.length > 0 && <TablePagination total={auditPager.total} offset={auditPager.offset} limit={auditPager.limit}
            onPageChange={auditPager.setOffset} onPageSizeChange={auditPager.setLimit} disabled={loading || saving !== null} />}
        </>
      )}
    </section>
  );
}
