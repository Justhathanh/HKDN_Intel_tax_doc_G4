import AdminDashboard from "../pages/Dashboard/AdminDashboard";
import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  BrowserRouter, NavLink, Navigate, Route, Routes, useLocation, useNavigate,
} from "react-router-dom";
import {
  Activity, ArrowUpRight, Building2, ChevronRight, Database,
  FileCheck, FileDown, Files, History, LayoutDashboard, Menu, X, ShieldCheck,
  UploadCloud, UserRound, Users,
} from "lucide-react";
import { roleLabels, roleMenus, pages } from "../auth/permissions";
import {
  clearSession,
  completeOidcCallback,
  getAccessToken,
  getAuthConfig,
  loginWithPassword,
  loginWithKeycloak,
  logout,
} from "../auth/oidc";
import { apiRequest } from "../services/api";
import { createBatch, listClients } from "../services/clientService";
import { ACCEPT, messageFor, uploadDocument, validateFile } from "../uploadDocument";
import Clients from "../pages/Clients/Clients";
import Review from "../pages/Review/Review";
import ManagerApproval from "../pages/Approval/ManagerApproval";
import Exports from "../pages/Exports/Exports";
import Engagements from "../pages/Engagements/Engagements";
import AdminUsers from "../pages/AdminUsers/AdminUsers";
import FileApprovalModal from "../pages/Upload/FileApprovalModal";
import { listReturnedDocuments, requesterScope } from "../services/triageService";
import ClassificationPanel from "../pages/DocumentDetail/ClassificationPanel";
import { getClassification } from "../pages/DocumentDetail/classification.js";
import SearchForm from "../components/SearchForm";
import { matchesSearch } from "../components/search.js";
import AccountMenu from "../components/AccountMenu";
import "../styles/portal.css";
import "../styles/responsiveUx.css";

const icons = {
  clients: Building2,
  upload: UploadCloud,
  documents: Files,
  jobs: History,
  review: FileCheck,
  approval: ShieldCheck,
  exports: FileDown,
  engagements: Users,
  permissions: ShieldCheck,
};

function rolesFor(me) {
  return [...new Set([
    ...(me?.system_roles || []),
    ...(me?.engagements || []).flatMap((item) => item.roles || []),
  ])];
}

function menusFor(me) {
  return [...new Set(rolesFor(me).flatMap((role) => roleMenus[role] || []))];
}

// ---- Danh sách "Kết quả tiếp nhận": luôn GỘP, không bao giờ ghi đè ----
function fromManifest(item, batchId) {
  return {
    batchId,
    file: item.file_name,
    ok: ["accepted", "duplicate"].includes(item.outcome),
    outcome: item.outcome,
    status: item.status || item.outcome,
    error: item.reason || item.outcome,
    submissionId: item.submission_id,
    documentId: item.document_id,
    receivedAt: item.received_at,
  };
}

function resultKey(item) {
  if (item.local) return `local:${item.localId}`;
  return [
    "m",
    item.batchId,
    item.submissionId ?? "",
    item.documentId ?? "",
    item.file,
    item.outcome,
  ].join(":");
}

function mergeResults(current, incoming) {
  // Bản ghi cục bộ (fallback / lỗi mạng) sẽ được thay bằng bản từ Backend khi đã có.
  const persistedFiles = new Set(
    incoming
      .filter((item) => !item.local && item.ok)
      .map((item) => `${item.batchId}:${item.file}`)
  );

  const merged = new Map();
  [...current, ...incoming].forEach((item) => {
    if (item.local && persistedFiles.has(`${item.batchId}:${item.file}`)) return;
    const key = resultKey(item);
    merged.set(key, { ...merged.get(key), ...item });
  });

  return [...merged.values()];
}

function LoginPage({ config, error, onLogin, busy }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");

  const isPassword = config?.mode === "password";
  const isOidc = config?.mode === "oidc";

  async function submit(event) {
    event.preventDefault();
    await onLogin(username, password);
  }

  return (
    <div className="login">
      <div className="loginbrand">
        <div className="logo">TH</div>
        <h1>THTAX</h1>
        <p>Hệ thống quản lý chứng từ thuế nội bộ.</p>

        <div className="login-features">
          <div><ShieldCheck /> Xác thực và phân quyền tập trung</div>
          <div><Files /> Tiếp nhận và xử lý chứng từ</div>
          <div><Database /> Bảo toàn dữ liệu và bằng chứng gốc</div>
        </div>
      </div>

      <div className="loginform">
        <h1>Đăng nhập THTAX</h1>
        <p className="muted">
          Sử dụng tài khoản được quản trị viên cấp để truy cập hệ thống.
        </p>

        {error && <div className="notice" role="alert">{error}</div>}

        {isPassword && (
          <form onSubmit={submit}>
            <label>
              Tên đăng nhập
              <input
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                placeholder="Nhập tên đăng nhập"
                autoComplete="username"
                required
              />
            </label>

            <label>
              Mật khẩu
              <input
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                placeholder="Nhập mật khẩu"
                autoComplete="current-password"
                required
              />
            </label>

            <button
              type="submit"
              disabled={busy || !username.trim() || !password}
            >
              {busy ? "Đang xác thực..." : "Đăng nhập"}
            </button>
          </form>
        )}

        {isOidc && (
          <button onClick={() => onLogin()} disabled={busy}>
            {busy ? "Đang chuyển hướng..." : "Đăng nhập bằng SSO"}
          </button>
        )}

        {config?.mode === "none" && (
          <div className="notice">
            Chưa thể đăng nhập. Vui lòng liên hệ quản trị viên.
          </div>
        )}
      </div>
    </div>
  );
}

function Dashboard({ me, menus }) {
  const [clients, setClients] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;

    listClients()
      .then((data) => {
        if (active) setClients(data || []);
      })
      .catch((err) => {
        if (active) setError(err.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  const engagementCount = (me.engagements || []).length;

  const cards = [
    {
      label: "Khách hàng được truy cập",
      value: loading ? "—" : clients.length,
      icon: Building2,
    },
    {
      label: "Engagement được phân công",
      value: engagementCount,
      icon: Users,
    },
    {
      label: "Vai trò đang hiệu lực",
      value: rolesFor(me).length,
      icon: ShieldCheck,
    },
    {
      label: "Trạng thái xác thực",
      value: "Đã xác thực",
      icon: FileCheck,
    },
  ];

  return (
    <section>
      <div className="dashboard-hero">
        <div>
          <h1>Không gian làm việc</h1>
          <p>{me.user_id}</p>
          <span>Quản lý và theo dõi chứng từ thuế.</span>
        </div>
        <div className="hero-art">
          <ShieldCheck size={88} strokeWidth={1} />
        </div>
      </div>

      {error && <div className="notice">{error}</div>}

      <div className="stats">
        {cards.map(({ label, value, icon: Icon }, index) => (
          <div className="panel stat" key={label}>
            <div className={`stat-icon tone-${index}`}>
              <Icon size={22} />
            </div>
            <p>{label}</p>
            <strong>{value}</strong>
          </div>
        ))}
      </div>

      <div className="panel">
        <div className="toolbar">
          <div>
            <h2>Quyền đang hiệu lực</h2>
          </div>
        </div>

        <div className="quick">
          {rolesFor(me).map((role) => (
            <span className="tag" key={role}>
              {roleLabels[role] || role}
            </span>
          ))}
          {rolesFor(me).length === 0 && (
            <p className="empty">Tài khoản chưa được cấp vai trò.</p>
          )}
        </div>
      </div>

      <div className="panel">
        <div className="toolbar">
          <div>
            <h2>Truy cập nhanh</h2>
            <p className="muted">
              Các chức năng tài khoản được phép sử dụng.
            </p>
          </div>
          <Activity size={22} />
        </div>

        <div className="quick">
          {menus.map((id) => {
            const Icon = icons[id] || Files;

            return (
              <NavLink key={id} to={`/${id}`}>
                <Icon size={21} />
                <strong>{pages[id]}</strong>
                <ArrowUpRight size={16} />
              </NavLink>
            );
          })}
        </div>
      </div>
    </section>
  );
}

function UploadPage({ activeBatch, setActiveBatch, results, setResults, me }) {
  const [inspection, setInspection] = useState(null);
  const isRequester = (me?.engagements || []).some((scope) => scope.roles?.includes("requester"));
  const isReviewer = (me?.engagements || []).some((scope) => scope.roles?.includes("reviewer"));
  const isManager = (me?.engagements || []).some((scope) => scope.roles?.includes("engagement_manager"));

  function refreshInspectionResults(batchId) {
    apiRequest(`/batches/${encodeURIComponent(batchId)}/manifest`)
      .then((manifest) => setResults((current) =>
        mergeResults(current, (manifest?.items || []).map((item) => fromManifest(item, batchId)))))
      .catch((err) => setError(err.message));
  }
  const [clients, setClients] = useState([]);
  const [clientId, setClientId] = useState("");
  const [engagementId, setEngagementId] = useState("");
  const [files, setFiles] = useState([]);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");

  const activeBatchRef = useRef(activeBatch);
  activeBatchRef.current = activeBatch;

  useEffect(() => {
    let active = true;

    listClients()
      .then((data) => {
        if (!active) return;

        setClients(data || []);

        // Nếu đang có batch, chọn lại đúng khách hàng/engagement của batch đó
        // để không vô tình tạo batch mới khi quay lại trang.
        const batch = activeBatchRef.current;
        const batchClient = batch
          ? (data || []).find((item) => String(item.id) === String(batch.clientId))
          : null;

        if (batchClient) {
          setClientId(batchClient.id);
          setEngagementId(batch.engagementId);
          return;
        }

        const first = (data || []).find((item) =>
          item.engagements?.some((eng) =>
            eng.my_roles?.some((role) =>
              ["requester"].includes(role)
            )
          )
        );

        if (first) {
          setClientId(first.id);

          const engagement = first.engagements.find((item) =>
            item.my_roles?.some((role) =>
              ["requester"].includes(role)
            )
          );

          setEngagementId(engagement?.engagement_id || "");
        }
      })
      .catch((err) => {
        if (active) setError(err.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  // Gộp lịch sử từ Backend vào danh sách hiện có khi mở lại trang hoặc đổi batch.
  // Không xoá / không thay thế danh sách: lỗi hoặc manifest rỗng không làm mất kết quả.
  useEffect(() => {
    if (!activeBatch?.id) return undefined;

    let active = true;
    const batchId = activeBatch.id;

    apiRequest(`/batches/${encodeURIComponent(batchId)}/manifest`)
      .then((manifest) => {
        if (!active) return;
        const items = (manifest?.items || []).map((item) =>
          fromManifest(item, batchId)
        );
        setResults((current) => mergeResults(current, items));
      })
      .catch((err) => {
        if (active) setError(`Không thể tải lịch sử batch: ${err.message}`);
      });

    return () => { active = false; };
  }, [activeBatch?.id, setResults]);

  const availableClients = clients.filter((client) =>
    client.engagements?.some((eng) =>
      eng.my_roles?.some((role) =>
        ["requester"].includes(role)
      )
    )
  );

  const selectedClient = availableClients.find(
    (item) => item.id === clientId
  );

  const engagements = (selectedClient?.engagements || []).filter((eng) =>
    eng.my_roles?.some((role) =>
      ["requester"].includes(role)
    )
  );

  function handleClientChange(event) {
    const nextClientId = event.target.value;

    const nextClient = availableClients.find(
      (item) => item.id === nextClientId
    );

    const nextEngagementId = nextClient?.engagements?.find((eng) =>
      eng.my_roles?.some((role) =>
        ["requester"].includes(role)
      )
    )?.engagement_id || "";

    setClientId(nextClientId);
    setEngagementId(nextEngagementId);
    setActiveBatch(null);
  }

  function handleEngagementChange(event) {
    setEngagementId(event.target.value);
    setActiveBatch(null);
  }

  function handleFileSelection(event) {
    const input = event.currentTarget;
    const selected = Array.from(input.files || []);

    setFiles((current) => {
      const seen = new Set(
        current.map((file) =>
          `${file.name}-${file.size}-${file.lastModified}`
        )
      );

      const additional = selected.filter((file) => {
        const key = `${file.name}-${file.size}-${file.lastModified}`;

        if (seen.has(key)) return false;

        seen.add(key);
        return true;
      });

      return [...current, ...additional];
    });

    input.value = "";
  }

  async function submit(event) {
    event.preventDefault();
    setError("");

    const invalid = files.find((file) => validateFile(file));

    if (invalid) {
      setError(
        messageFor(validateFile(invalid), "File không hợp lệ.")
      );
      return;
    }

    if (!clientId || !engagementId || files.length === 0) {
      setError(
        "Hãy chọn khách hàng, engagement và ít nhất một chứng từ."
      );
      return;
    }

    setUploading(true);

    try {
      let batch = activeBatch;

      const canReuseBatch =
        batch &&
        String(batch.clientId) === String(clientId) &&
        String(batch.engagementId) === String(engagementId);

      if (!canReuseBatch) {
        const createdBatch = await createBatch({
          client_id: clientId,
          engagement_id: engagementId,
        });

        batch = {
          id: createdBatch.id,
          clientId,
          engagementId,
        };

        setActiveBatch(batch);
      }

      const token = await getAccessToken();
      const uploaded = [];

      for (const file of files) {
        try {
          const receipt = await uploadDocument(
            batch.id,
            file,
            crypto.randomUUID(),
            { Authorization: `Bearer ${token}` }
          );

          uploaded.push({
            file: file.name,
            ok: true,
            receipt,
            source: file,
          });
        } catch (err) {
          uploaded.push({
            file: file.name,
            ok: false,
            error: err.message || "Upload thất bại.",
            source: file,
          });
        }
      }

      const localResults = uploaded.map((item) => ({
        local: true,
        localId: crypto.randomUUID(),
        batchId: batch.id,
        file: item.file,
        ok: item.ok,
        status: item.ok ? "accepted" : undefined,
        error: item.error,
      }));

      // Backend manifest là nguồn dữ liệu chuẩn nhưng chỉ được GỘP vào danh sách cũ.
      try {
        const manifest = await apiRequest(
          `/batches/${encodeURIComponent(batch.id)}/manifest`
        );
        const persisted = (manifest?.items || []).map((item) =>
          fromManifest(item, batch.id)
        );
        // Lỗi mạng chưa được Backend ghi nhận vẫn hiển thị để người dùng retry.
        const localFailures = localResults.filter((item) => !item.ok);
        setResults((current) =>
          mergeResults(current, [...persisted, ...localFailures])
        );
        if (requesterScope(me, { client_id: clientId, engagement_id: engagementId }) && persisted.length) {
          setInspection({ batchId: batch.id });
        }
      } catch (manifestError) {
        setError(`Upload đã chạy nhưng không tải được lịch sử batch: ${manifestError.message}`);
        setResults((current) => mergeResults(current, localResults));
      }

      // Chỉ giữ lại các file upload thất bại để người dùng thử lại.
      setFiles(
        uploaded
          .filter((item) => !item.ok)
          .map((item) => item.source)
      );
    } catch (err) {
      setError(
        err.message || "Không thể tạo batch hoặc upload chứng từ."
      );
    } finally {
      setUploading(false);
    }
  }

  function startNewBatch() {
    setActiveBatch(null);
  }

  return (
    <section>
      <div className="enterprise-heading">
        <div>

          <h1>Tiếp nhận chứng từ</h1>
          <p className="muted">
            Tiếp nhận nhiều chứng từ trong cùng một batch theo engagement
            được cấp quyền.
          </p>
        </div>
      </div>

      <div className="panel">
        {error && (
          <div className="notice" role="alert">
            {error}
          </div>
        )}

        {loading ? (
          <p className="empty">Đang tải khách hàng và engagement...</p>
        ) : (
          <form onSubmit={submit}>
            <label className="field-label">
              Khách hàng
              <select
                value={clientId}
                onChange={handleClientChange}
                disabled={uploading}
                required
              >
                <option value="">Chọn khách hàng</option>
                {availableClients.map((client) => (
                  <option key={client.id} value={client.id}>
                    {client.name} — {client.tax_id}
                  </option>
                ))}
              </select>
            </label>

            <label className="field-label">
              Engagement
              <select
                value={engagementId}
                onChange={handleEngagementChange}
                disabled={uploading}
                required
              >
                <option value="">Chọn engagement</option>
                {engagements.map((eng) => (
                  <option
                    key={eng.engagement_id}
                    value={eng.engagement_id}
                  >
                    {eng.engagement_id}
                  </option>
                ))}
              </select>
            </label>

            <label className="drop premium-drop">
              <UploadCloud size={40} />
              <strong>Chọn chứng từ PDF, JPG, PNG hoặc XML</strong>
              <span>
                Tối đa 20 MiB mỗi file. PDF tối đa 30 trang.
              </span>
              <input
                type="file"
                multiple
                accept={ACCEPT}
                disabled={uploading}
                onChange={handleFileSelection}
              />
            </label>

            {files.map((file, index) => (
              <div
                className="file"
                key={`${file.name}-${file.size}-${file.lastModified}-${index}`}
              >
                <Files size={20} />
                <strong>{file.name}</strong>
                <span>
                  {(file.size / 1024 / 1024).toFixed(2)} MiB
                </span>
                <span>
                  {validateFile(file)
                    ? messageFor(validateFile(file), "Không hợp lệ")
                    : "Sẵn sàng"}
                </span>
              </div>
            ))}

            <div className="upload-actions">
              <button
                type="button"
                className="secondary"
                onClick={() => setFiles([])}
                disabled={uploading || files.length === 0}
              >
                Xóa danh sách
              </button>

              <button
                type="button"
                className="secondary"
                onClick={startNewBatch}
                disabled={uploading || !activeBatch}
              >
                Bắt đầu batch mới
              </button>

              <button
                type="submit"
                disabled={
                  uploading ||
                  !files.length ||
                  !engagementId ||
                  !clientId
                }
              >
                {uploading
                  ? "Đang tải lên..."
                  : activeBatch
                    ? "Gửi vào batch hiện tại"
                    : "Tạo batch và gửi chứng từ"}
              </button>
            </div>

            {activeBatch && (
              <div className="notice">
                Batch hiện tại: <strong>{activeBatch.id}</strong>
                <br />
                Các lần gửi tiếp theo sẽ bổ sung chứng từ vào batch này.
              </div>
            )}
          </form>
        )}

        {!loading && availableClients.length === 0 && (
          <p className="empty">
            Tài khoản chưa được cấp quyền requester hoặc
            engagement_manager trong engagement nào.
          </p>
        )}
      </div>

      {results.length > 0 && (
        <div className="panel">
          <h2>Kết quả tiếp nhận</h2>

          {results.map((item, index) => (
            <div className="file" key={`${resultKey(item)}-${index}`}>
              <strong>{item.file}</strong>
              <span>
                {item.ok
                  ? `Đã nhận — ${item.status || item.outcome || "accepted"}`
                  : item.error}
              </span>
              {isRequester && item.batchId && !item.local && (
                <button className="secondary" type="button"
                  onClick={() => setInspection({ batchId: item.batchId, documentId: item.documentId, submissionId: item.submissionId })}>
                  Kiểm tra tiếp nhận
                </button>
              )}
            </div>
          ))}
        </div>
      )}
      {inspection && (
        <FileApprovalModal
          key={inspection.batchId} batchId={inspection.batchId}
          initialDocumentId={inspection.documentId} initialSubmissionId={inspection.submissionId} me={me}
          onClose={() => setInspection(null)}
          onChanged={() => refreshInspectionResults(inspection.batchId)}
          onSupplement={(batch) => {
            setClientId(batch.client_id);
            setEngagementId(batch.engagement_id);
            setFiles([]);
            setActiveBatch({ id: batch.batch_id, clientId: batch.client_id, engagementId: batch.engagement_id });
            setInspection(null);
          }}
        />
      )}
    </section>
  );
}


function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleString("vi-VN");
}

function formatBytes(value) {
  if (value == null) return "—";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(2)} MB`;
}

const statusLabels = {
  accepted: "Đã tiếp nhận",
  duplicate: "Trùng lặp",
  rejected: "Bị từ chối",
  quarantined: "Cách ly",
  received: "Đã tiếp nhận",
  queued: "Đang chờ",
  running: "Đang xử lý",
  succeeded: "Thành công",
  failed: "Thất bại",
  dead_letter: "Thất bại cuối",
  needs_review: "Cần kiểm tra",
  needs_ocr: "Cần OCR",
  approved: "Đã duyệt",
  waiting_manager_approval: "Chờ Manager phê duyệt",
  needs_resubmission: "Cần bổ sung / gửi lại",
  returned: "Trả về Reviewer",
  in_review: "Đang được Reviewer kiểm tra",
  processing_retry: "Chờ xử lý lại",
  manual_investigation: "Chờ điều tra thủ công",
  superseded: "Đã thay thế",
};

function StatusBadge({ value }) {
  const status = String(value || "unknown").toLowerCase();
  return (
    <span className={`thtax-status status-${status}`}>
      {statusLabels[status] || value || "Chưa xác định"}
    </span>
  );
}

function DocumentDetail({ item, onClose }) {
  const [document, setDocument] = useState(null);
  const [extraction, setExtraction] = useState(null);
  const [jobs, setJobs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [classificationUnavailable, setClassificationUnavailable] = useState(false);

  useEffect(() => {
    let active = true;
    let timer;
    setLoading(true);
    setError("");
    setDocument(null);
    setExtraction(null);
    setJobs([]);
    setClassificationUnavailable(false);

    async function load() {
      setError("");

      const id = encodeURIComponent(item.document_id);

      const results = await Promise.allSettled([
        apiRequest(`/documents/${id}`),
        apiRequest(`/documents/${id}/extraction`),
        apiRequest(`/documents/${id}/jobs?job_type=extract`),
      ]);

      if (!active) return;

      if (results[0].status === "fulfilled") {
        setDocument(results[0].value);
      }

      if (results[1].status === "fulfilled") {
        setExtraction(results[1].value);
      }

      setClassificationUnavailable(
        results[0].status === "rejected" || results[1].status === "rejected"
      );

      if (results[2].status === "fulfilled") {
        setJobs(results[2].value?.items || []);
      }

      const failed = results.filter((result) => result.status === "rejected");
      if (failed.length === results.length) {
        setError(failed[0].reason?.message || "Không thể tải chi tiết chứng từ.");
      } else if (failed.length) {
        setError("Một số thông tin chưa tải được. Hãy thử tải lại.");
      }

      setLoading(false);
      const latestJob = results[2].status === "fulfilled" ? results[2].value?.latest : null;
      if (latestJob && ["queued", "running"].includes(latestJob.status)) {
        timer = setTimeout(load, 3000);
      }
    }

    load();

    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [item.document_id]);

  const fields = extraction?.fields || [];
  const fieldValidations = extraction?.field_validations || [];
  const documentValidations = extraction?.document_validations || [];
  const run = extraction?.run;

  return (
    <section className="panel thtax-detail">
      <div className="section-heading">
        <div>

          <h2>Chi tiết chứng từ</h2>
          <p className="muted">{item.file_name}</p>
        </div>
        <button className="secondary" type="button" onClick={onClose}>
          Đóng
        </button>
      </div>

      {loading && <p className="empty">Đang tải thông tin chứng từ...</p>}
      {error && <div className="alert error">{error}</div>}

      {!loading && document && (
        <>
          <h3>Thông tin tài liệu</h3>
          <div className="thtax-info-grid">
            <div><span>Tên file</span><strong>{document.file_name}</strong></div>
            <div><span>Dung lượng</span><strong>{formatBytes(document.size)}</strong></div>
            <div><span>Loại MIME</span><strong>{document.mime_type || "—"}</strong></div>
            <div><span>Số trang</span><strong>{document.page_count ?? "—"}</strong></div>
            <div><span>Trạng thái</span><StatusBadge value={document.status} /></div>
            <div><span>Người gửi</span><strong>{document.uploaded_by || "—"}</strong></div>
            <div><span>Thời điểm tiếp nhận</span><strong>{formatDate(document.received_at)}</strong></div>
          </div>

          <div className="thtax-hash">
            <span>SHA-256</span>
            <code>{document.sha256 || "—"}</code>
          </div>
        </>
      )}

      {!loading && (
        <>
          <ClassificationPanel
            classification={getClassification(item.document_id, document, extraction)}
            unavailable={classificationUnavailable}
          />

          <h3>Kết quả trích xuất OCR</h3>

          {!run ? (
            <p className="empty">
              Chưa có kết quả trích xuất. Tài liệu có thể đang chờ Worker xử lý
              hoặc chưa tạo Extraction Run.
            </p>
          ) : (
            <>
              <div className="thtax-info-grid">
                <div><span>Trạng thái OCR</span><StatusBadge value={run.status} /></div>
                <div><span>Engine</span><strong>{run.extractor_name || "—"}</strong></div>
                <div><span>Phiên bản</span><strong>{run.extractor_version || "—"}</strong></div>
                <div><span>Bắt đầu</span><strong>{formatDate(run.started_at)}</strong></div>
                <div><span>Kết thúc</span><strong>{formatDate(run.finished_at)}</strong></div>
                <div><span>Mã lỗi</span><strong>{run.error_code || "—"}</strong></div>
              </div>

              {fields.length > 0 ? (
                <div className="scroll">
                  <table className="thtax-table ux-card-table" role="table">
                    <thead role="rowgroup">
                      <tr role="row">
                        <th role="columnheader" scope="col">Trường dữ liệu</th>
                        <th role="columnheader" scope="col">Giá trị gốc</th>
                        <th role="columnheader" scope="col">Giá trị chuẩn hóa</th>
                        <th role="columnheader" scope="col">Độ tin cậy</th>
                        <th role="columnheader" scope="col">Trạng thái</th>
                      </tr>
                    </thead>
                    <tbody role="rowgroup">
                      {fields.map((field) => (
                        <tr role="row" key={field.id}>
                          <td role="cell" data-label="Trường dữ liệu">{field.field_name}</td>
                          <td role="cell" data-label="Giá trị gốc">{field.raw_value ?? "—"}</td>
                          <td role="cell" data-label="Giá trị chuẩn hóa">{field.normalized_value ?? "—"}</td>
                          <td role="cell" data-label="Độ tin cậy">
                            {field.confidence == null
                              ? "—"
                              : `${(Number(field.confidence) * 100).toFixed(1)}%`}
                          </td>
                          <td role="cell" data-label="Trạng thái"><StatusBadge value={field.field_status} /></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="empty">Extraction Run chưa có trường dữ liệu.</p>
              )}
            </>
          )}

          <h3>Kiểm tra dữ liệu</h3>
          {fieldValidations.length === 0 && documentValidations.length === 0 ? (
            <p className="empty">Chưa có kết quả validation.</p>
          ) : (
            <div className="thtax-validation-list">
              {fieldValidations.map((validation) => (
                <div className="thtax-validation" key={validation.id}>
                  <StatusBadge value={validation.status} />
                  <strong>{validation.rule_code}</strong>
                  <span>{validation.message || "Không có mô tả"}</span>
                </div>
              ))}
              {documentValidations.map((validation) => (
                <div className="thtax-validation" key={validation.id}>
                  <StatusBadge value={validation.status} />
                  <strong>{validation.rule_code}</strong>
                  <span>{validation.message || "Không có mô tả"}</span>
                </div>
              ))}
            </div>
          )}

          <h3>Lịch sử xử lý tài liệu</h3>
          {jobs.length === 0 ? (
            <p className="empty">Chưa có Processing Job.</p>
          ) : (
            <div className="scroll">
              <table className="thtax-table ux-card-table" role="table">
                <thead role="rowgroup">
                  <tr role="row">
                    <th role="columnheader" scope="col">Lần chạy</th>
                    <th role="columnheader" scope="col">Loại xử lý</th>
                    <th role="columnheader" scope="col">Trạng thái</th>
                    <th role="columnheader" scope="col">Bắt đầu</th>
                    <th role="columnheader" scope="col">Kết thúc</th>
                    <th role="columnheader" scope="col">Lỗi</th>
                  </tr>
                </thead>
                <tbody role="rowgroup">
                  {jobs.map((job) => (
                    <tr role="row" key={job.job_id}>
                      <td role="cell" data-label="Lần chạy">{job.attempt_no}/{job.max_attempts}</td>
                      <td role="cell" data-label="Loại xử lý">{job.job_type}</td>
                      <td role="cell" data-label="Trạng thái"><StatusBadge value={job.display_status || job.status} /></td>
                      <td role="cell" data-label="Bắt đầu">{formatDate(job.started_at)}</td>
                      <td role="cell" data-label="Kết thúc">{formatDate(job.finished_at)}</td>
                      <td role="cell" data-label="Lỗi">{job.error?.message || job.error?.code || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </section>
  );
}

function DocumentsPage({ me, setActiveBatch }) {
  const navigate = useNavigate();
  const [inspection, setInspection] = useState(null);
  const [returned, setReturned] = useState(null);
  const [returnedOffset, setReturnedOffset] = useState(0);
  const [returnedError, setReturnedError] = useState("");
  const [returnedLoading, setReturnedLoading] = useState(false);
  const isRequester = (me?.engagements || []).some((scope) => scope.roles?.includes("requester"));
  const isReviewer = (me?.engagements || []).some((scope) => scope.roles?.includes("reviewer"));
  const isManager = (me?.engagements || []).some((scope) => scope.roles?.includes("engagement_manager"));

  async function loadReturned(nextOffset = 0) {
    setReturnedLoading(true);
    setReturnedError("");
    try {
      const data = await listReturnedDocuments(nextOffset);
      setReturned(data);
      setReturnedOffset(nextOffset);
    } catch (err) {
      setReturned(null);
      setReturnedError(err.message);
    } finally {
      setReturnedLoading(false);
    }
  }
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const [selected, setSelected] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const limit = 50;

  async function load() {
    setLoading(true);
    setError("");
    try {
      const [submissions, workflow] = await Promise.all([
        apiRequest(`/submissions?limit=${limit}&offset=${offset}`),
        apiRequest(`/workflow-history?limit=${limit}&offset=${offset}`),
      ]);
      const workflowItems = (workflow?.items || []).map((item) => ({
        ...item,
        submission_id: item.event_id,
        outcome: item.event,
        history_role: item.role,
        received_at: item.event_at,
      }));
      setItems([...(submissions?.items || []), ...workflowItems]);
      setTotal((submissions?.total || 0) + (workflow?.total || 0));
    } catch (err) {
      setError(err.message || "Không thể tải danh sách chứng từ.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, [offset]);

  const visibleItems = items.filter((item) => {
    const matchesKeyword = matchesSearch(search, item.file_name, item.uploaded_by, item.document_id, item.batch_id);

    const matchesFilter =
      filter === "all" ||
      (filter === "accepted" && ["accepted", "duplicate"].includes(item.outcome)) ||
      (filter === "rejected" && item.outcome === "rejected") ||
      (filter === "processing" && ["queued", "running", "processing"].includes(item.status));

    return matchesKeyword && matchesFilter;
  });

  return (
    <section>
      <div className="enterprise-heading">
        <div>

          <h1>Danh sách chứng từ</h1>
          <p className="muted">{isRequester && !isReviewer && !isManager ? "Theo dõi chứng từ do bạn gửi và kết quả tiếp nhận." : "Theo dõi các chứng từ và hoạt động nghiệp vụ do chính bạn thực hiện trong từng Engagement."}</p>
        </div>
        <button className="secondary" type="button" onClick={load} disabled={loading}>
          Làm mới
        </button>
      </div>

      {isRequester && (
        <div className="panel">
          <div className="g97-actions">
            <button type="button" className="secondary" disabled={returnedLoading}
              onClick={() => loadReturned(0)}>Chứng từ cần bổ sung / gửi lại</button>
            {returned && <button type="button" className="secondary"
              onClick={() => setReturned(null)}>Ẩn danh sách</button>}
          </div>
          {returnedError && <p role="alert" className="g97-error">{returnedError}</p>}
          {returnedLoading && <p>Đang tải danh sách trả về...</p>}
          {!returnedLoading && returned && (
            <>
              {returned.items?.filter((item) => requesterScope(me, item) && item.uploaded_by === me.user_id)
                .map((item) => (
                  <div className="file" key={item.batch_id + ":" + item.document_id}>
                    <strong>{item.file_name}</strong>
                    <span>{item.engagement_id} · Cần bổ sung</span>
                    <button type="button" className="secondary"
                      onClick={() => setInspection({ batchId: item.batch_id, documentId: item.document_id, submissionId: item.submission_id })}>
                      Xem yêu cầu
                    </button>
                  </div>
                ))}
              {returned.total === 0 && <p>Không có chứng từ cần bổ sung.</p>}
              <div className="g97-actions">
                <button type="button" className="secondary" disabled={!returnedOffset}
                  onClick={() => loadReturned(Math.max(0, returnedOffset - 50))}>Trước</button>
                <button type="button" className="secondary" disabled={returnedOffset + 50 >= returned.total}
                  onClick={() => loadReturned(returnedOffset + 50)}>Tiếp</button>
              </div>
            </>
          )}
        </div>
      )}

      <div className="panel">
        <div className="thtax-toolbar">
          <SearchForm value={search} onSearch={setSearch} disabled={loading}
            label="Tìm chứng từ" placeholder="Tên file, người gửi, mã chứng từ…"
            scope="Tìm trong trang hiện tại." />
          <select aria-label="Lọc trạng thái" value={filter} onChange={(event) => setFilter(event.target.value)}>
            <option value="all">Tất cả trạng thái</option>
            <option value="accepted">Đã tiếp nhận</option>
            <option value="processing">Đang xử lý</option>
            <option value="rejected">Bị từ chối</option>
          </select>
        </div>

        {error && <div className="alert error">{error}</div>}
        {loading ? (
          <p className="empty">Đang tải danh sách...</p>
        ) : visibleItems.length === 0 ? (
          <p className="empty">Không tìm thấy chứng từ phù hợp.</p>
        ) : (
          <div className="scroll">
            <table className="thtax-table ux-card-table" role="table">
              <thead role="rowgroup">
                <tr role="row">
                  <th role="columnheader" scope="col">Tên file</th>
                  <th role="columnheader" scope="col">{isRequester && !isReviewer && !isManager ? "Kết quả tiếp nhận" : "Hoạt động"}</th>
                  <th role="columnheader" scope="col">Trạng thái xử lý</th>
                  <th role="columnheader" scope="col">Trạng thái nghiệp vụ</th>
                  <th role="columnheader" scope="col">Người gửi</th>
                  <th role="columnheader" scope="col">{isRequester && !isReviewer && !isManager ? "Thời điểm gửi" : "Thời điểm hoạt động"}</th>
                  <th role="columnheader" scope="col">Chi tiết</th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                {visibleItems.map((item) => (
                  <tr role="row" key={item.event_id || item.submission_id}>
                    <td role="cell" data-label="Tên file">
                      <strong>{item.file_name}</strong>
                      <div className="muted">{formatBytes(item.size)}</div>
                    </td>
                    <td role="cell" data-label={item.history_role ? "Hoạt động" : "Kết quả tiếp nhận"}>
                      {item.history_role ? ({
                        field_corrected: "Reviewer chỉnh sửa dữ liệu",
                        review_marked_ready: "Reviewer xác nhận hồ sơ",
                        review_submitted: "Reviewer gửi kết quả xử lý",
                        approved: "EM phê duyệt",
                        rejected: "EM từ chối",
                        returned: item.returned_to === "reviewer" ? "EM trả Reviewer" : "EM trả Requester",
                      }[item.outcome] || item.outcome) : <StatusBadge value={item.outcome} />}
                    </td>
                    <td role="cell" data-label="Trạng thái xử lý"><StatusBadge value={item.status || item.outcome} /></td>
                    <td role="cell" data-label="Trạng thái nghiệp vụ"><StatusBadge value={item.review_status || "Chưa chuyển xử lý"} /></td>
                    <td role="cell" data-label="Người gửi">{item.uploaded_by || "—"}</td>
                    <td role="cell" data-label="Thời điểm gửi">{formatDate(item.history_role ? item.event_at : item.received_at)}</td>
                    <td role="cell" data-label="Chi tiết">
                      {(item.document_id || (isRequester && item.batch_id)) ? (
                        <button
                          className="secondary"
                          type="button"
                          onClick={() => isRequester && !item.history_role && item.batch_id
                            ? setInspection({ batchId: item.batch_id, documentId: item.document_id, submissionId: item.submission_id })
                            : setSelected(item)}
                        >
                          Xem
                        </button>
                      ) : (
                        <span className="muted">{item.reason || "Không tạo tài liệu"}</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <div className="thtax-pagination">
          <span>{search || filter !== "all" ? `${visibleItems.length} kết quả trên trang · ` : ""}{total} bản ghi</span>
          <div>
            <button
              className="secondary"
              type="button"
              disabled={offset === 0 || loading}
              onClick={() => setOffset((value) => Math.max(0, value - limit))}
            >
              Trước
            </button>
            <button
              className="secondary"
              type="button"
              disabled={offset + limit >= total || loading}
              onClick={() => setOffset((value) => value + limit)}
            >
              Tiếp
            </button>
          </div>
        </div>
      </div>

      {selected && (
        <DocumentDetail
          key={selected.document_id}
          item={selected}
          onClose={() => setSelected(null)}
        />
      )}
      {inspection && (
        <FileApprovalModal
          key={inspection.batchId} batchId={inspection.batchId}
          initialDocumentId={inspection.documentId} initialSubmissionId={inspection.submissionId} me={me}
          onClose={() => setInspection(null)}
          onChanged={() => { load(); if (returned) loadReturned(returnedOffset); }}
          onSupplement={(batch) => {
            setActiveBatch({ id: batch.batch_id, clientId: batch.client_id, engagementId: batch.engagement_id });
            setInspection(null);
            navigate("/upload");
          }}
        />
      )}
    </section>
  );
}

function ProcessingHistoryPage() {
  const [rows, setRows] = useState([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(null);

  async function load() {
    setLoading(true);
    setError("");

    try {
      const [submissions, workflow] = await Promise.all([
        apiRequest("/submissions?limit=200&offset=0"),
        apiRequest("/workflow-history?limit=200&offset=0"),
      ]);
      const documents = [...new Map(
        [...(submissions?.items || []), ...(workflow?.items || [])]
          .filter((item) => item.document_id)
          .map((item) => [item.document_id, item])
      ).values()];

      const results = await Promise.allSettled(
        documents.map(async (item) => {
          const data = await apiRequest(
            `/documents/${encodeURIComponent(item.document_id)}/jobs?job_type=extract`
          );
          return { item, jobs: data?.items || [] };
        })
      );

      const nextRows = results
        .filter((result) => result.status === "fulfilled")
        .flatMap((result) => {
          const { item, jobs } = result.value;
          return jobs.map((job) => ({ ...job, file_name: item.file_name }));
        })
        .sort((a, b) => new Date(b.created_at) - new Date(a.created_at));

      setRows(nextRows);

      if (results.some((result) => result.status === "rejected")) {
        setError("Một số lịch sử xử lý không tải được.");
      }
    } catch (err) {
      setError(err.message || "Không thể tải lịch sử xử lý.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  const visibleRows = rows.filter(job => matchesSearch(search, job.file_name, job.document_id, job.status, job.display_status));
  return (
    <section>
      <div className="enterprise-heading">
        <div>

          <h1>Lịch sử xử lý</h1>
          <p className="muted">Theo dõi từng lần Worker thực hiện xử lý chứng từ.</p>
        </div>
        <button className="secondary" type="button" onClick={load} disabled={loading}>
          Làm mới
        </button>
      </div>

      <div className="panel">
        <SearchForm value={search} onSearch={setSearch} disabled={loading} label="Tìm lịch sử xử lý"
          placeholder="Tên chứng từ, mã chứng từ, trạng thái…" scope="Tìm trong lịch sử đã tải." />
        {error && <div className="alert error">{error}</div>}
        {loading ? (
          <p className="empty">Đang tải lịch sử xử lý...</p>
        ) : visibleRows.length === 0 ? (
          <p className="empty">Không có lịch sử xử lý phù hợp.</p>
        ) : (
          <div className="scroll">
            <table className="thtax-table ux-card-table" role="table">
              <thead role="rowgroup">
                <tr role="row">
                  <th role="columnheader" scope="col">Tên chứng từ</th>
                  <th role="columnheader" scope="col">Lần chạy</th>
                  <th role="columnheader" scope="col">Trạng thái Job</th>
                  <th role="columnheader" scope="col">Thời điểm tạo</th>
                  <th role="columnheader" scope="col">Thời gian xử lý</th>
                  <th role="columnheader" scope="col">Lỗi</th>
                  <th role="columnheader" scope="col">Chi tiết</th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                {visibleRows.map((job) => (
                  <tr role="row" key={job.job_id}>
                    <td role="cell" data-label="Tên chứng từ">{job.file_name}</td>
                    <td role="cell" data-label="Lần chạy">{job.attempt_no}/{job.max_attempts}</td>
                    <td role="cell" data-label="Trạng thái Job"><StatusBadge value={job.display_status || job.status} /></td>
                    <td role="cell" data-label="Thời điểm tạo">{formatDate(job.created_at)}</td>
                    <td role="cell" data-label="Thời gian xử lý">{job.duration_ms == null ? "—" : `${job.duration_ms} ms`}</td>
                    <td role="cell" data-label="Lỗi">{job.error?.message || job.error?.code || "—"}</td>
                    <td role="cell" data-label="Chi tiết">
                      <button
                        className="secondary"
                        type="button"
                        onClick={() => setSelected(job.document_id)}
                      >
                        Xem
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {selected && (
        <DocumentDetail
          key={selected}
          item={{ document_id: selected, file_name: rows.find((row) => row.document_id === selected)?.file_name }}
          onClose={() => setSelected(null)}
        />
      )}
    </section>
  );
}


function Placeholder({ title }) {
  return (
    <section>
      <div className="enterprise-heading">
        <div>

          <h1>{title}</h1>
          <p className="muted">
            API nghiệp vụ này chưa được nối vào màn hình hiện tại.
          </p>
        </div>
      </div>

      <div className="panel">
        <p className="empty">
          Chức năng đang chờ hoàn thiện API và giao diện nghiệp vụ.
        </p>
      </div>
    </section>
  );
}

function Portal() {
  const [auth, setAuth] = useState({
    status: "loading",
    config: null,
    me: null,
    error: "",
  });
  const [busy, setBusy] = useState(false);
  const [loginError, setLoginError] = useState("");
  const [activeBatch, setActiveBatch] = useState(null);
  const [uploadResults, setUploadResults] = useState([]);

  const [hydratedFor, setHydratedFor] = useState(null);

  // Khôi phục batch + danh sách kết quả theo tài khoản sau khi điều hướng / tải lại.
  useEffect(() => {
    const userId = auth.me?.user_id;
    if (!userId) return;

    try {
      const savedBatch = sessionStorage.getItem(`thtax:active-upload-batch:${userId}`);
      if (savedBatch) setActiveBatch(JSON.parse(savedBatch));
    } catch {
      sessionStorage.removeItem(`thtax:active-upload-batch:${userId}`);
    }

    try {
      const savedResults = sessionStorage.getItem(`thtax:upload-results:${userId}`);
      if (savedResults) setUploadResults(JSON.parse(savedResults));
    } catch {
      sessionStorage.removeItem(`thtax:upload-results:${userId}`);
    }

    setHydratedFor(userId);
  }, [auth.me?.user_id]);

  // Chỉ ghi lại sau khi đã khôi phục xong, tránh xoá nhầm dữ liệu đã lưu.
  useEffect(() => {
    const userId = auth.me?.user_id;
    if (!userId || hydratedFor !== userId) return;
    const key = `thtax:active-upload-batch:${userId}`;
    if (activeBatch?.id) sessionStorage.setItem(key, JSON.stringify(activeBatch));
    else sessionStorage.removeItem(key);
  }, [auth.me?.user_id, hydratedFor, activeBatch]);

  useEffect(() => {
    const userId = auth.me?.user_id;
    if (!userId || hydratedFor !== userId) return;
    const key = `thtax:upload-results:${userId}`;
    try {
      if (uploadResults.length) {
        sessionStorage.setItem(key, JSON.stringify(uploadResults.slice(-500)));
      } else {
        sessionStorage.removeItem(key);
      }
    } catch {
      // Storage đầy hoặc bị chặn: bỏ qua, danh sách vẫn còn trong bộ nhớ.
    }
  }, [auth.me?.user_id, hydratedFor, uploadResults]);

  const navigate = useNavigate();
  const location = useLocation();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const menuButton = useRef(null);
  const sidebarClose = useRef(null);
  useEffect(() => { setSidebarOpen(false); }, [location.pathname]);
  useEffect(() => {
    if (!sidebarOpen) return;
    sidebarClose.current?.focus();
    const escape = event => { if (event.key === "Escape") { setSidebarOpen(false); menuButton.current?.focus(); } };
    const media = window.matchMedia("(min-width: 901px)");
    const resize = event => { if (event.matches) setSidebarOpen(false); };
    document.addEventListener("keydown", escape);
    media.addEventListener("change", resize);
    return () => { document.removeEventListener("keydown", escape); media.removeEventListener("change", resize); };
  }, [sidebarOpen]);

  useEffect(() => {
    let active = true;

    async function initialize() {
      try {
        const config = await getAuthConfig();

        await completeOidcCallback(config);

        const token = await getAccessToken(config);

        if (!token) {
          if (active) {
            setAuth({
              status: "anonymous",
              config,
              me: null,
              error: "",
            });
          }
          return;
        }

        const me = await apiRequest("/me");

        if (active) {
          setAuth({
            status: "authenticated",
            config,
            me,
            error: "",
          });
        }
      } catch (error) {
        clearSession();

        if (active) {
          setAuth({
            status: "anonymous",
            config: null,
            me: null,
            error:
              error.message ||
              "Không thể khởi tạo phiên đăng nhập.",
          });
        }
      }
    }

    initialize();

    return () => {
      active = false;
    };
  }, []);

  const menus = useMemo(() => menusFor(auth.me), [auth.me]);

  async function handleLogin(username, password) {
    setBusy(true);
    setLoginError("");

    try {
      if (auth.config?.mode === "oidc") {
        await loginWithKeycloak(auth.config);
        return;
      }

      await loginWithPassword(username, password);

      const me = await apiRequest("/me");

      setAuth((current) => ({
        ...current,
        status: "authenticated",
        me,
      }));
    } catch (error) {
      clearSession();
      setLoginError(error.message || "Đăng nhập thất bại.");
    } finally {
      setBusy(false);
    }
  }

  async function handleLogout() {
    const userId = auth.me?.user_id;
    if (userId) {
      sessionStorage.removeItem(`thtax:active-upload-batch:${userId}`);
      sessionStorage.removeItem(`thtax:upload-results:${userId}`);
    }
    setActiveBatch(null);
    setUploadResults([]);
    await logout(auth.config);
  }

  if (auth.status === "loading") {
    return (
      <div className="login">
        <div className="loginform">
          <h1>Đang khởi tạo THTAX...</h1>
          <p className="muted">
            Đang kiểm tra cấu hình xác thực và phiên làm việc.
          </p>
        </div>
      </div>
    );
  }

  if (auth.status !== "authenticated") {
    return (
      <LoginPage
        config={auth.config}
        error={loginError || auth.error}
        onLogin={handleLogin}
        busy={busy}
      />
    );
  }

  const roleNames = rolesFor(auth.me);

  if (roleNames.length === 0) {
    return (
      <div className="login">
        <div className="loginform">
          <h1>Chưa được cấp quyền</h1>
          <p className="muted">
            Tài khoản {auth.me.user_id} đã xác thực nhưng chưa có
            vai trò được cấp. Vui lòng liên hệ quản trị viên.
          </p>
          <button onClick={handleLogout}>Đăng xuất</button>
        </div>
      </div>
    );
  }

  const currentPage =
    location.pathname.split("/").filter(Boolean)[0] || "dashboard";

  const pageName = pages[currentPage] || "Dashboard";

  return (
    <div className="shell">
      {sidebarOpen && <button type="button" className="ux-nav-backdrop" aria-label="Đóng menu" onClick={() => { setSidebarOpen(false); menuButton.current?.focus(); }} />}
      <aside id="workspace-navigation" className={sidebarOpen ? "ux-sidebar-open" : ""}>
        <div className="brand">
          <div className="logo">TH</div>
          <div>
            <b>THTAX</b>
            <small>Enterprise Platform</small>
          </div>
          <button ref={sidebarClose} type="button" className="ux-sidebar-close" aria-label="Đóng điều hướng" onClick={() => { setSidebarOpen(false); menuButton.current?.focus(); }}><X size={20} /></button>
        </div>

        <div className="navlabel">KHÔNG GIAN LÀM VIỆC</div>

        <nav>
          <NavLink to="/" end onClick={() => setSidebarOpen(false)}>
            <LayoutDashboard size={19} />
            Dashboard
          </NavLink>

          {menus.map((id) => {
            const Icon = icons[id] || Files;

            return (
              <NavLink key={id} to={`/${id}`} onClick={() => setSidebarOpen(false)}>
                <Icon size={19} />
                {pages[id]}
              </NavLink>
            );
          })}
        </nav>

        <footer>
          <div className="sidebar-profile">
            <UserRound size={22} />
            <div>
              <strong>{auth.me.user_id}</strong>
              <small>
                {roleNames
                  .map((role) => roleLabels[role] || role)
                  .join(", ")}
              </small>
            </div>
          </div>
        </footer>
      </aside>

      <div className="workspace">
        <header>
          <div className="ux-header-left">
            <button ref={menuButton} type="button" className="ux-menu-toggle secondary" aria-label={sidebarOpen ? "Đóng menu" : "Mở menu"}
              aria-expanded={sidebarOpen} aria-controls="workspace-navigation" onClick={() => setSidebarOpen(value => !value)}>
              {sidebarOpen ? <X size={22} /> : <Menu size={22} />}
            </button>
            <div className="breadcrumbs" aria-label="Đường dẫn trang">
              {currentPage === "dashboard" ? <span aria-current="page">Dashboard</span> : <><NavLink to="/">Dashboard</NavLink><ChevronRight size={15} aria-hidden="true" /><span aria-current="page">{pageName}</span></>}
            </div>
          </div>
          <div className="header-actions">
            <AccountMenu me={auth.me} roleLabels={roleLabels} roleNames={roleNames} onLogout={handleLogout} locationKey={location.pathname}/>
          </div>
        </header>

        <main>
          <Routes>
            <Route
              index
              element={
  auth.me?.system_roles?.includes("administrator")
    ? <AdminDashboard />
    : <Dashboard me={auth.me} menus={menus} />
}
            />

            {menus.map((id) => (
              <Route
                key={id}
                path={id}
                element={
                  id === "clients" ? (
                    <Clients me={auth.me} />
                  ) : id === "upload" ? (
                    <UploadPage
                      me={auth.me}
                      activeBatch={activeBatch}
                      setActiveBatch={setActiveBatch}
                      results={uploadResults}
                      setResults={setUploadResults}
                    />
                  ) : id === "documents" ? (
                    <DocumentsPage
                      me={auth.me}
                      setActiveBatch={setActiveBatch}
                    />
                  ) : id === "jobs" ? (
                    <ProcessingHistoryPage />
                  ) : id === "review" ? (
                    <Review me={auth.me} />
                  ) : id === "approval" ? (
                    <ManagerApproval me={auth.me} />
                  ) : id === "exports" ? (
                    <Exports me={auth.me} />
                  ) : id === "engagements" ? (
                    <Engagements me={auth.me} />
                  ) : id === "permissions" ? (
                    <AdminUsers me={auth.me} />
                  ) : (
                    <Placeholder title={pages[id]} />
                  )

                }
              />
            ))}

            <Route
              path="*"
              element={<Navigate to="/" replace />}
            />
          </Routes>
        </main>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <Portal />
    </BrowserRouter>
  );
}
