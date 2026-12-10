import React, { useEffect, useMemo, useState } from "react";
import {
  BrowserRouter, NavLink, Navigate, Route, Routes, useLocation, useNavigate,
} from "react-router-dom";
import {
  Activity, ArrowUpRight, Building2, ChevronRight, Clock, Database,
  FileCheck, Files, History, LayoutDashboard, LogOut, ShieldCheck,
  UploadCloud, UserRound, Users,
} from "lucide-react";
import { roleLabels, roleMenus, pages } from "../auth/permissions";
import {
  clearSession, completeOidcCallback, getAccessToken, getAuthConfig,
  loginWithDev, loginWithKeycloak, logout,
} from "../auth/oidc";
import { apiRequest } from "../services/api";
import { createBatch, listClients } from "../services/clientService";
import { ACCEPT, messageFor, uploadDocument, validateFile } from "../uploadDocument";
import Clients from "../pages/Clients/Clients";
import "../styles/portal.css";

const icons = {
  clients: Building2,
  upload: UploadCloud,
  documents: Files,
  jobs: History,
  review: FileCheck,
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

function LoginPage({ config, error, onLogin, onDevLogin, busy }) {
  const [userId, setUserId] = useState("");
  const isDev = config?.mode === "dev";
  return (
    <div className="login">
      <div className="loginbrand">
        <div className="logo">TH</div>
        <div className="hero-label">ENTERPRISE PLATFORM</div>
        <h1>THTAX</h1>
        <p>Intelligent Tax Document Ingestion</p>
        <p>Hệ thống quản lý chứng từ thuế nội bộ.</p>
        <div className="login-features">
          <div><ShieldCheck /> Xác thực tập trung và phân quyền</div>
          <div><Files /> Tiếp nhận và xử lý chứng từ</div>
          <div><Database /> Bảo toàn dữ liệu và bằng chứng gốc</div>
        </div>
      </div>
      <div className="loginform">
        <span className="tag">{isDev ? "DEVELOPMENT LOGIN" : "SECURE WORKSPACE"}</span>
        <h1>Đăng nhập THTAX</h1>
        <p className="muted">
          {isDev
            ? "Đăng nhập phát triển bằng mã người dùng đã được cấp quyền trong Backend."
            : "Bạn sẽ được chuyển đến Keycloak để xác thực tài khoản và MFA."}
        </p>
        {error && <div className="notice" role="alert">{error}</div>}
        {isDev ? (
          <form onSubmit={(event) => { event.preventDefault(); onDevLogin(userId); }}>
            <label>
              Mã người dùng
              <input
                value={userId}
                onChange={(event) => setUserId(event.target.value)}
                placeholder="Nhập user_id đã được cấp role"
                autoComplete="username"
                required
              />
            </label>
            <button disabled={busy || !userId.trim()}>{busy ? "Đang xác thực..." : "Đăng nhập"}</button>
          </form>
        ) : (
          <button onClick={onLogin} disabled={busy || config?.mode !== "oidc"}>
            {busy ? "Đang chuyển đến Keycloak..." : "Đăng nhập bằng Keycloak"}
          </button>
        )}
        {config?.mode === "none" && (
          <div className="notice">Backend chưa cấu hình Keycloak hoặc chế độ đăng nhập phát triển.</div>
        )}
        <div className="login-disclaimer">
          <ShieldCheck size={18} />
          <span>Quyền truy cập được Backend xác minh ở từng API. Frontend không tự cấp quyền.</span>
        </div>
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
      .then((data) => { if (active) setClients(data || []); })
      .catch((err) => { if (active) setError(err.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  const engagementCount = (me.engagements || []).length;
  const cards = [
    { label: "Khách hàng được truy cập", value: loading ? "—" : clients.length, icon: Building2 },
    { label: "Engagement được phân công", value: engagementCount, icon: Users },
    { label: "Vai trò đang hiệu lực", value: rolesFor(me).length, icon: ShieldCheck },
    { label: "Trạng thái xác thực", value: "Đã xác thực", icon: FileCheck },
  ];

  return (
    <section>
      <div className="dashboard-hero">
        <div>
          <div className="hero-label">THTAX ENTERPRISE</div>
          <h1>Không gian làm việc</h1>
          <p>{me.user_id}</p>
          <span>Dữ liệu và chức năng được giới hạn theo quyền Backend cấp.</span>
        </div>
        <div className="hero-art"><ShieldCheck size={88} strokeWidth={1} /></div>
      </div>
      {error && <div className="notice">{error}</div>}
      <div className="stats">
        {cards.map(({ label, value, icon: Icon }, index) => (
          <div className="panel stat" key={label}>
            <div className={`stat-icon tone-${index}`}><Icon size={22} /></div>
            <p>{label}</p>
            <strong>{value}</strong>
            <small>{label === "Trạng thái xác thực" ? "Keycloak / JWT" : "Nguồn: Backend /me"}</small>
          </div>
        ))}
      </div>
      <div className="panel">
        <div className="toolbar">
          <div><h2>Quyền đang hiệu lực</h2><p className="muted">Đọc trực tiếp từ Backend, không chọn role thủ công.</p></div>
          <span className="tag">RBAC</span>
        </div>
        <div className="quick">
          {rolesFor(me).map((role) => <span className="tag" key={role}>{roleLabels[role] || role}</span>)}
          {rolesFor(me).length === 0 && <p className="empty">Tài khoản chưa được cấp vai trò.</p>}
        </div>
      </div>
      <div className="panel">
        <div className="toolbar">
          <div><h2>Truy cập nhanh</h2><p className="muted">Các chức năng tài khoản được phép sử dụng.</p></div>
          <Activity size={22} />
        </div>
        <div className="quick">
          {menus.map((id) => {
            const Icon = icons[id] || Files;
            return <NavLink key={id} to={`/${id}`}><Icon size={21} /><strong>{pages[id]}</strong><ArrowUpRight size={16} /></NavLink>;
          })}
        </div>
      </div>
    </section>
  );
}

function UploadPage({ me }) {
  const [clients, setClients] = useState([]);
  const [clientId, setClientId] = useState("");
  const [engagementId, setEngagementId] = useState("");
  const [files, setFiles] = useState([]);
  const [results, setResults] = useState([]);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    listClients()
      .then((data) => {
        if (!active) return;
        setClients(data || []);
        const first = (data || []).find((item) => item.engagements?.some((eng) =>
          eng.my_roles?.some((role) => ["requester", "engagement_manager"].includes(role))
        ));
        if (first) {
          setClientId(first.id);
          const engagement = first.engagements.find((item) =>
            item.my_roles?.some((role) => ["requester", "engagement_manager"].includes(role))
          );
          setEngagementId(engagement?.engagement_id || "");
        }
      })
      .catch((err) => { if (active) setError(err.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  const availableClients = clients.filter((client) =>
    client.engagements?.some((eng) =>
      eng.my_roles?.some((role) => ["requester", "engagement_manager"].includes(role))
    )
  );
  const selectedClient = availableClients.find((item) => item.id === clientId);
  const engagements = (selectedClient?.engagements || []).filter((eng) =>
    eng.my_roles?.some((role) => ["requester", "engagement_manager"].includes(role))
  );

  async function submit(event) {
    event.preventDefault();
    setError("");
    setResults([]);
    const invalid = files.find((file) => validateFile(file));
    if (invalid) {
      setError(messageFor(validateFile(invalid), "File không hợp lệ."));
      return;
    }
    if (!clientId || !engagementId || files.length === 0) {
      setError("Hãy chọn khách hàng, engagement và ít nhất một chứng từ.");
      return;
    }

    setUploading(true);
    try {
      const batch = await createBatch({ client_id: clientId, engagement_id: engagementId });
      const token = await getAccessToken();
      const uploaded = [];
      for (const file of files) {
        try {
          const receipt = await uploadDocument(
            batch.id,
            file,
            crypto.randomUUID(),
            { Authorization: `Bearer ${token}` },
          );
          uploaded.push({ file: file.name, ok: true, receipt });
        } catch (err) {
          uploaded.push({ file: file.name, ok: false, error: err.message || "Upload thất bại." });
        }
      }
      setResults(uploaded);
      if (uploaded.every((item) => item.ok)) setFiles([]);
    } catch (err) {
      setError(err.message || "Không thể tạo batch hoặc upload chứng từ.");
    } finally {
      setUploading(false);
    }
  }

  return (
    <section>
      <div className="enterprise-heading">
        <div><div className="eyebrow">DOCUMENT INTAKE</div><h1>Tiếp nhận chứng từ</h1><p className="muted">Tạo batch theo engagement được cấp quyền và gửi file gốc đến Backend.</p></div>
      </div>
      <div className="panel">
        {error && <div className="notice" role="alert">{error}</div>}
        {loading ? <p className="empty">Đang tải khách hàng và engagement...</p> : (
          <form onSubmit={submit}>
            <label className="field-label">Khách hàng
              <select value={clientId} onChange={(event) => {
                const next = availableClients.find((item) => item.id === event.target.value);
                setClientId(event.target.value);
                setEngagementId(next?.engagements?.find((eng) =>
                  eng.my_roles?.some((role) => ["requester", "engagement_manager"].includes(role))
                )?.engagement_id || "");
              }} required>
                <option value="">Chọn khách hàng</option>
                {availableClients.map((client) => <option key={client.id} value={client.id}>{client.name} — {client.tax_id}</option>)}
              </select>
            </label>
            <label className="field-label">Engagement
              <select value={engagementId} onChange={(event) => setEngagementId(event.target.value)} required>
                <option value="">Chọn engagement</option>
                {engagements.map((eng) => <option key={eng.engagement_id} value={eng.engagement_id}>{eng.engagement_id}</option>)}
              </select>
            </label>
            <label className="drop premium-drop">
              <UploadCloud size={40} />
              <strong>Chọn chứng từ PDF, JPG, PNG hoặc XML</strong>
              <span>Tối đa 20 MiB mỗi file. PDF tối đa 30 trang do Backend kiểm tra.</span>
              <input type="file" multiple accept={ACCEPT} onChange={(event) => setFiles(Array.from(event.target.files || []))} />
            </label>
            {files.map((file) => (
              <div className="file" key={`${file.name}-${file.lastModified}`}>
                <Files size={20} /><strong>{file.name}</strong>
                <span>{(file.size / 1024 / 1024).toFixed(2)} MiB</span>
                <span>{validateFile(file) ? messageFor(validateFile(file), "Không hợp lệ") : "Sẵn sàng"}</span>
              </div>
            ))}
            <div className="upload-actions">
              <button type="button" className="secondary" onClick={() => setFiles([])} disabled={uploading}>Xóa danh sách</button>
              <button type="submit" disabled={uploading || !files.length || !engagementId}>{uploading ? "Đang tải lên..." : "Tạo batch và gửi chứng từ"}</button>
            </div>
          </form>
        )}
        {!loading && availableClients.length === 0 && <p className="empty">Tài khoản chưa được cấp quyền requester hoặc engagement_manager trong engagement nào.</p>}
      </div>
      {results.length > 0 && <div className="panel">
        <h2>Kết quả tiếp nhận</h2>
        {results.map((item) => <div className="file" key={item.file}>
          <strong>{item.file}</strong>
          <span>{item.ok ? `Đã nhận — ${item.receipt.status}` : item.error}</span>
        </div>)}
      </div>}
    </section>
  );
}

function Placeholder({ title }) {
  return <section><div className="enterprise-heading"><div><div className="eyebrow">THTAX WORKSPACE</div><h1>{title}</h1><p className="muted">API nghiệp vụ này chưa được nối vào màn hình hiện tại.</p></div></div><div className="panel"><p className="empty">Chức năng đang chờ hoàn thiện API và giao diện nghiệp vụ.</p></div></section>;
}

function Portal() {
  const [auth, setAuth] = useState({ status: "loading", config: null, me: null, error: "" });
  const [busy, setBusy] = useState(false);
  const [loginError, setLoginError] = useState("");
  const navigate = useNavigate();
  const location = useLocation();

  useEffect(() => {
    let active = true;
    async function initialize() {
      try {
        const config = await getAuthConfig();
        await completeOidcCallback(config);
        const token = await getAccessToken(config);
        if (!token) {
          if (active) setAuth({ status: "anonymous", config, me: null, error: "" });
          return;
        }
        const me = await apiRequest("/me");
        if (active) setAuth({ status: "authenticated", config, me, error: "" });
      } catch (error) {
        clearSession();
        if (active) setAuth({ status: "anonymous", config: null, me: null, error: error.message || "Không thể khởi tạo phiên đăng nhập." });
      }
    }
    initialize();
    return () => { active = false; };
  }, []);

  const menus = useMemo(() => menusFor(auth.me), [auth.me]);

  async function handleDevLogin(userId) {
    setBusy(true);
    setLoginError("");
    try {
      await loginWithDev(userId);
      const me = await apiRequest("/me");
      setAuth((current) => ({ ...current, status: "authenticated", me }));
    } catch (error) {
      clearSession();
      setLoginError(error.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleLogin() {
    setBusy(true);
    setLoginError("");
    try {
      await loginWithKeycloak(auth.config);
    } catch (error) {
      setLoginError(error.message);
      setBusy(false);
    }
  }

  async function handleLogout() {
    await logout(auth.config);
  }

  if (auth.status === "loading") {
    return <div className="login"><div className="loginform"><h1>Đang khởi tạo THTAX...</h1><p className="muted">Đang kiểm tra cấu hình xác thực và phiên làm việc.</p></div></div>;
  }

  if (auth.status !== "authenticated") {
    return <LoginPage config={auth.config} error={loginError || auth.error} onLogin={handleLogin} onDevLogin={handleDevLogin} busy={busy} />;
  }

  const roleNames = rolesFor(auth.me);
  if (roleNames.length === 0) {
    return <div className="login"><div className="loginform">
      <span className="tag">AUTHENTICATED</span><h1>Chưa được cấp quyền</h1>
      <p className="muted">Tài khoản {auth.me.user_id} đã xác thực nhưng chưa có system role hoặc engagement role.</p>
      <button onClick={handleLogout}>Đăng xuất</button>
    </div></div>;
  }

  const currentPage = location.pathname.split("/").filter(Boolean)[0] || "dashboard";
  const pageName = pages[currentPage] || "Dashboard";

  return (
    <div className="shell">
      <aside>
        <div className="brand"><div className="logo">TH</div><div><b>THTAX</b><small>Enterprise Platform</small></div></div>
        <div className="navlabel">KHÔNG GIAN LÀM VIỆC</div>
        <nav>
          <NavLink to="/" end><LayoutDashboard size={19} />Dashboard</NavLink>
          {menus.map((id) => {
            const Icon = icons[id] || Files;
            return <NavLink key={id} to={`/${id}`}><Icon size={19} />{pages[id]}</NavLink>;
          })}
        </nav>
        <footer>
          <div className="sidebar-profile"><UserRound size={22} /><div><strong>{auth.me.user_id}</strong><small>{roleNames.map((role) => roleLabels[role] || role).join(", ")}</small></div></div>
        </footer>
      </aside>
      <div className="workspace">
        <header>
          <div className="breadcrumbs">Workspace <ChevronRight size={15} /> {pageName}</div>
          <div className="header-actions"><span className="tag">AUTHENTICATED</span><UserRound size={19} /><b>{auth.me.user_id}</b><button className="secondary logout-button" onClick={handleLogout}><LogOut size={16} />Đăng xuất</button></div>
        </header>
        <main>
          <div className="notice"><ShieldCheck size={16} /> Quyền được Backend xác minh ở từng API. Giao diện chỉ hiển thị chức năng theo /me.</div>
          <Routes>
            <Route index element={<Dashboard me={auth.me} menus={menus} />} />
            {menus.map((id) => <Route key={id} path={id} element={
              id === "clients" ? <Clients /> :
              id === "upload" ? <UploadPage me={auth.me} /> :
              <Placeholder title={pages[id]} />
            } />)}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}

export default function App() {
  return <BrowserRouter><Portal /></BrowserRouter>;
}
