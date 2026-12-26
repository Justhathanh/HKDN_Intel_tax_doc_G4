import AdminSettings from "./AdminSettings";
import React, { useEffect, useState } from "react";
import { apiRequest } from "../../services/api";

function AdminDashboardOverview() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    setData(null);

    apiRequest("/admin/dashboard")
      .then(result => {
        if (active) setData(result);
      })
      .catch(err => {
        if (active) setError(err.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => { active = false; };
  }, [refresh]);

  const cards = data ? [
    ["Tổng chứng từ", data.total_documents],
    ["Tổng lô chứng từ", data.total_batches],
    ["Tổng hồ sơ Engagement", data.total_engagements],
    ["Chứng từ đã xử lý", data.processed_documents],
    ["Chứng từ lỗi", data.failed_documents],
    ["Lượt xử lý lỗi", data.failed_jobs],
    ["Lượt retry", data.retry_jobs],
  ] : [];

  return (
    <section>
      <div className="dashboard-hero">
        <div>
          <div className="hero-label">THTAX ADMIN</div>
          <h1>Tổng quan hệ thống</h1>
          <p>Thống kê vận hành toàn hệ thống</p>
          <span>Chỉ hiển thị dữ liệu tổng hợp.</span>
        </div>
      </div>

      <div className="panel">
        <div className="toolbar">
          <span>Nguồn dữ liệu: Backend API</span>
          <button
            className="secondary"
            disabled={loading}
            onClick={() => setRefresh(v => v + 1)}
          >
            Làm mới dữ liệu
          </button>
        </div>
      </div>

      {loading && <div className="notice">Đang tải thống kê...</div>}
      {error && <div className="notice">{error}</div>}

      {data && (
        <>
          <div className="stats">
            {cards.map(([label, value]) => (
              <div className="panel stat" key={label}>
                <p>{label}</p>
                <strong>{value ?? "—"}</strong>
                <small>Dữ liệu thực từ Backend</small>
              </div>
            ))}
          </div>

          {[
            ["Trạng thái chứng từ", data.document_status],
            ["Trạng thái xử lý", data.job_status]
          ].map(([title, statuses]) => (
            <div className="panel" key={title}>
              <h2>{title}</h2>
              <table className="thtax-table" style={{width: "100%"}}>
                <thead>
                  <tr>
                    <th>Trạng thái</th>
                    <th>Số lượng</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(statuses || {}).map(([key, value]) => (
                    <tr key={key}>
                      <td>{key}</td>
                      <td>{value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}

          <div className="panel">
            <h2>Xu hướng vận hành 7 ngày</h2>
            <p className="muted">Múi giờ: {data.timezone}</p>
            <div style={{overflowX: "auto"}}>
              <table className="thtax-table" style={{width: "100%"}}>
                <thead>
                  <tr>
                    <th>Ngày</th>
                    <th>Tiếp nhận</th>
                    <th>Xử lý thành công</th>
                    <th>Lỗi</th>
                    <th>Retry</th>
                  </tr>
                </thead>
                <tbody>
                  {(data.trend || []).map(day => (
                    <tr key={day.date}>
                      <td>{day.date}</td>
                      <td>{day.received}</td>
                      <td>{day.succeeded_jobs}</td>
                      <td>{day.failed_jobs}</td>
                      <td>{day.retries}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="notice">
            Dashboard không cung cấp ảnh gốc, nội dung chứng từ
            hoặc dữ liệu OCR.
          </div>
        </>
      )}
    </section>
  );
}


export default function AdminDashboard() {
  return (
    <>
      <AdminDashboardOverview />
      <AdminSettings />
    </>
  );
}
