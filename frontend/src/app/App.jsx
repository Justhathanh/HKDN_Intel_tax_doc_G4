
import React, { useState } from "react";
import {
  BrowserRouter, Routes, Route, Navigate,
  NavLink, useNavigate, useLocation
} from "react-router-dom";

import {
  LayoutDashboard, Users, ShieldCheck, Building2,
  History, ScrollText, LockKeyhole, FolderOpen,
  UploadCloud, Files, ScanText, BriefcaseBusiness,
  ChartNoAxesCombined, ArrowUpRight, ChevronRight,
  LogOut, UserRound, Activity, Database, Clock,
  FileCheck, AlertCircle, Info, Inbox, X
} from "lucide-react";

import { roles, pages } from "../auth/permissions";
import { ACCEPT, validateFile, messageFor } from "../uploadDocument";
import { pilotCompanies } from "../data/pilotCompanies";
import Clients from "../pages/Clients/Clients";
import "../styles/portal.css";

const icons = {
  users: Users,
  permissions: ShieldCheck,
  clients: Building2,
  jobs: History,
  audit: ScrollText,
  security: LockKeyhole,
  batches: FolderOpen,
  upload: UploadCloud,
  documents: Files,
  review: ScanText,
  engagements: BriefcaseBusiness,
  reports: ChartNoAxesCombined,
};

const stats = {
  administrator: [
    "Tài khoản", "Khách hàng",
    "Job thất bại", "Sự kiện bảo mật"
  ],
  requester: [
    "Đã gửi", "Đang xử lý",
    "Chờ duyệt", "Thất bại"
  ],
  reviewer: [
    "Chờ duyệt", "Đã duyệt",
    "Từ chối", "Cần bổ sung"
  ],
  engagement_manager: [
    "Engagement", "Hồ sơ thuế",
    "Chờ duyệt", "Hoàn thành"
  ],
};

const descriptions = {
  users: "Quản lý tài khoản người dùng nội bộ.",
  permissions: "Quản lý quyền truy cập theo công ty và Engagement.",
  clients: "Quản lý danh sách khách hàng Pilot.",
  jobs: "Theo dõi tiến trình xử lý, Retry và Dead Letter.",
  audit: "Theo dõi nhật ký hoạt động của hệ thống.",
  security: "Giám sát các sự kiện an toàn và bảo mật.",
  batches: "Quản lý hồ sơ chứng từ theo kỳ thuế.",
  upload: "Tiếp nhận và kiểm tra chứng từ thuế.",
  documents: "Tra cứu chứng từ trong phạm vi được cấp quyền.",
  review: "Đối chiếu chứng từ gốc và kết quả OCR.",
  engagements: "Quản lý hợp đồng và phạm vi dịch vụ.",
  reports: "Theo dõi tiến độ và chất lượng xử lý.",
};

const columns = {
  users: ["Tài khoản", "Vai trò", "Trạng thái"],
  permissions: ["Tài khoản", "Client", "Engagement", "Vai trò"],
  jobs: ["Job ID", "Chứng từ", "Trạng thái", "Retry"],
  audit: ["Thời gian", "Người dùng", "Hành động"],
  security: ["Thời gian", "Sự kiện", "Mức độ"],
  batches: ["Mã lô", "Khách hàng", "Kỳ thuế", "Trạng thái"],
  documents: ["Tên file", "Loại", "Trạng thái"],
  review: ["Chứng từ", "Trạng thái", "Người kiểm duyệt"],
  engagements: ["Mã Engagement", "Khách hàng", "Trạng thái"],
  reports: ["Chỉ số", "Giá trị"],
};

function PageHeading({ title, description, Icon }) {
  return (
    <div className="enterprise-heading">
      <div>
        <div className="eyebrow">THTAX WORKSPACE</div>
        <h1>{title}</h1>
        <p className="muted">{description}</p>
      </div>
      <div className="heading-icon">
        <Icon size={27} />
      </div>
    </div>
  );
}

function Upload() {
  const [files, setFiles] = useState([]);

  return (
    <>
      <div className="panel">
        <h2>Tiếp nhận chứng từ</h2>
        <p className="muted">
          PDF, JPG, PNG, XML · Tối đa 20 MiB.
          PDF tối đa 30 trang do Backend kiểm tra.
        </p>

        <label className="drop premium-drop">
          <UploadCloud size={48} />
          <strong>Chọn chứng từ từ máy tính</strong>
          <span>Hỗ trợ lựa chọn nhiều tài liệu</span>
          <input
            type="file"
            multiple
            accept={ACCEPT}
            onChange={e => setFiles(Array.from(e.target.files))}
          />
        </label>

        <h2>Danh sách đã chọn ({files.length})</h2>

        {files.length === 0 && (
          <p className="empty">Chưa chọn chứng từ.</p>
        )}

        {files.map((file, index) => {
          const err = validateFile(file);

          return (
            <div className="file" key={index}>
              <Files size={22} />
              <div className="file-name">
                <strong>{file.name}</strong>
                <small>
                  {(file.size / 1024 / 1024).toFixed(2)} MB
                </small>
              </div>
              <span>
                {err ? messageFor(err, err) : "Đạt kiểm tra sơ bộ"}
              </span>
              <button
                className="icon-button"
                aria-label="Xóa chứng từ"
                onClick={() => setFiles(old =>
                  old.filter((_, i) => i !== index)
                )}
              >
                <X size={18} />
              </button>
            </div>
          );
        })}

        <div className="upload-actions">
          <button
            className="secondary"
            onClick={() => setFiles([])}
          >
            Xóa danh sách
          </button>
          <button disabled>Gửi chứng từ</button>
        </div>

        <p className="muted">
          Chưa kết nối xác thực và danh sách batch từ Backend.
        </p>
      </div>
    </>
  );
}

function Page({ id }) {
  if (id === "clients") return <Clients />;

  const Icon = icons[id] || Files;

  return (
    <>
      <PageHeading
        title={pages[id]}
        description={descriptions[id]}
        Icon={Icon}
      />

      {id === "upload" ? <Upload /> : (
        <>
          <div className="overview-strip">
            {["Tổng dữ liệu", "Đang xử lý", "Hoàn thành"].map(
              (label, i) => (
                <div className="panel mini-stat" key={label}>
                  <span className="muted">{label}</span>
                  <strong>—</strong>
                  <small>Chờ dữ liệu Backend</small>
                </div>
              )
            )}
          </div>

          <div className="panel">
            <div className="toolbar">
              <div>
                <h2>{pages[id]}</h2>
                <p className="muted">Danh sách dữ liệu nghiệp vụ</p>
              </div>
              <span className="tag">Chưa kết nối API</span>
            </div>

            <div className="tablewrap">
              <table>
                <thead>
                  <tr>
                    {columns[id].map(column => (
                      <th key={column}>{column}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td colSpan={columns[id].length}>
                      <div className="empty-state">
                        <Inbox size={44} />
                        <h3>Chưa có dữ liệu</h3>
                        <p>
                          Dữ liệu sẽ hiển thị sau khi
                          tích hợp Backend.
                        </p>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </>
  );
}

function Dashboard({ role }) {
  const StatIcons = [Database, Building2, Clock, FileCheck];
  const allowedClients = roles[role].menus.includes("clients");

  return (
    <>
      <div className="dashboard-hero">
        <div>
          <div className="hero-label">THTAX ENTERPRISE</div>
          <h1>Không gian làm việc</h1>
          <p>{roles[role].label}</p>
          <span>
            Quản lý chứng từ thuế tập trung và theo dõi
            quy trình xử lý thông minh.
          </span>
        </div>
        <div className="hero-art">
          <ShieldCheck size={100} strokeWidth={1} />
        </div>
      </div>

      <div className="section-heading">
        <h2>Tổng quan nghiệp vụ</h2>
        <span className="tag">Pilot Workspace</span>
      </div>

      <div className="stats">
        {stats[role].map((label, index) => {
          const Icon = StatIcons[index];
          const isClient = label === "Khách hàng";

          return (
            <div className="panel stat" key={label}>
              <div className={`stat-icon tone-${index}`}>
                <Icon size={23} />
              </div>
              <p>{label}</p>
              <strong>
                {isClient ? pilotCompanies.length : "—"}
              </strong>
              <small>
                {isClient ? "Dataset mẫu" : "Chờ dữ liệu Backend"}
              </small>
            </div>
          );
        })}
      </div>

      <div className="dashboard-grid">
        <div className="panel">
          <div className="toolbar">
            <div>
              <h2>Hiệu suất xử lý</h2>
              <p className="muted">Theo dõi hoạt động hệ thống</p>
            </div>
            <Activity size={22} />
          </div>

          <div className="chart-placeholder">
            <ChartNoAxesCombined size={42} />
            <strong>Chưa có dữ liệu thống kê</strong>
            <small>Chờ kết nối API xử lý chứng từ</small>
          </div>

          <div className="chart-days">
            {["T2", "T3", "T4", "T5", "T6", "T7", "CN"].map(
              day => <span key={day}>{day}</span>
            )}
          </div>
        </div>

        <div className="panel">
          <h2>Quy trình nghiệp vụ</h2>
          <p className="muted">Vòng đời xử lý chứng từ</p>

          {[
            "Tiếp nhận chứng từ",
            "Kiểm tra và xác thực",
            "OCR và trích xuất",
            "Kiểm duyệt",
            "Hoàn thành hồ sơ"
          ].map((step, index) => (
            <div className="workflow-step" key={step}>
              <span>{index + 1}</span>
              <strong>{step}</strong>
              <ChevronRight size={16} />
            </div>
          ))}
        </div>
      </div>

      <div className="panel">
        <h2>Truy cập nhanh</h2>
        <p className="muted">Các chức năng theo vai trò hiện tại</p>

        <div className="quick">
          {roles[role].menus.map(id => {
            const Icon = icons[id] || Files;

            return (
              <NavLink key={id} to={"/" + id}>
                <Icon size={23} />
                <strong>{pages[id]}</strong>
                <ArrowUpRight size={17} />
              </NavLink>
            );
          })}
        </div>
      </div>

      {allowedClients && (
        <div className="panel">
          <div className="toolbar">
            <h2>Khách hàng Pilot</h2>
            <NavLink to="/clients">Xem tất cả →</NavLink>
          </div>

          {pilotCompanies.map(company => (
            <div className="company-row" key={company.taxId}>
              <div className="company-avatar">
                <Building2 size={22} />
              </div>
              <div className="company-info">
                <strong>{company.name}</strong>
                <small>MST: {company.taxId}</small>
              </div>
              <span>{company.industry}</span>
              <span className="tag">Dữ liệu mẫu</span>
            </div>
          ))}
        </div>
      )}

      <div className="panel">
        <h2>Hoạt động gần đây</h2>
        <div className="empty-state">
          <History size={36} />
          <p>Chưa có nhật ký hoạt động từ Backend.</p>
        </div>
      </div>
    </>
  );
}

function Portal() {
  const [role, setRole] = useState(null);
  const [choice, setChoice] = useState("requester");
  const nav = useNavigate();
  const location = useLocation();

  const currentPage = location.pathname.slice(1);
  const pageName = pages[currentPage] || "Dashboard";

  if (!role) {
    return (
      <div className="login">
        <div className="loginbrand">
          <div className="logo">TH</div>
          <div className="hero-label">ENTERPRISE PLATFORM</div>
          <h1>THTAX</h1>
          <p>Intelligent Tax Document Ingestion</p>
          <p>Hệ thống quản lý chứng từ thuế nội bộ</p>

          <div className="login-features">
            <div><ShieldCheck /> Kiểm soát và bảo mật</div>
            <div><ScanText /> Xử lý chứng từ thông minh</div>
            <div><Database /> Quản lý dữ liệu tập trung</div>
          </div>
        </div>

        <form
          className="loginform"
          onSubmit={e => {
            e.preventDefault();
            setRole(choice);
            nav("/", { replace: true });
          }}
        >
          <span className="tag">PILOT WORKSPACE</span>
          <h1>Chào mừng trở lại</h1>
          <p className="muted">
            Truy cập không gian làm việc THTAX.
          </p>

          <label>
            Vai trò làm việc
            <select
              value={choice}
              onChange={e => setChoice(e.target.value)}
            >
              {Object.entries(roles).map(([id, item]) => (
                <option key={id} value={id}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>

          <button>Truy cập hệ thống →</button>

          <div className="login-disclaimer">
            <Info size={18} />
            <span>
              Môi trường mô phỏng. Chưa tích hợp
              đăng nhập xác thực.
            </span>
          </div>
        </form>
      </div>
    );
  }

  return (
    <div className="shell">
      <aside>
        <div className="brand">
          <div className="logo">TH</div>
          <div>
            <b>THTAX</b>
            <small>Enterprise Platform</small>
          </div>
        </div>

        <div className="navlabel">KHÔNG GIAN LÀM VIỆC</div>

        <nav>
          <NavLink to="/" end>
            <LayoutDashboard size={20} />
            Dashboard
          </NavLink>

          {roles[role].menus.map(id => {
            const Icon = icons[id] || Files;

            return (
              <NavLink key={id} to={"/" + id}>
                <Icon size={20} />
                {pages[id]}
              </NavLink>
            );
          })}
        </nav>

        <footer>
          <div className="sidebar-profile">
            <UserRound size={23} />
            <div>
              <strong>{roles[role].label}</strong>
              <small>Pilot Workspace</small>
            </div>
          </div>
        </footer>
      </aside>

      <div className="workspace">
        <header>
          <div className="breadcrumbs">
            Workspace <ChevronRight size={15} /> {pageName}
          </div>

          <div className="header-actions">
            <span className="tag">DEMO</span>
            <div className="header-avatar">
              <UserRound size={20} />
            </div>
            <b>{roles[role].label}</b>
            <button
              className="secondary logout-button"
              onClick={() => {
                setRole(null);
                nav("/", { replace: true });
              }}
            >
              <LogOut size={17} /> Đăng xuất
            </button>
          </div>
        </header>

        <main>
          <div className="notice">
            <AlertCircle size={17} />
            Môi trường mô phỏng giao diện.
            Không sử dụng chứng từ thật.
          </div>

          <Routes>
            <Route index element={<Dashboard role={role} />} />

            {Object.keys(pages).map(id => (
              <Route
                key={id}
                path={id}
                element={
                  roles[role].menus.includes(id)
                    ? <Page id={id} />
                    : (
                      <div className="panel">
                        <h1>403 — Không có quyền</h1>
                        <NavLink to="/">Về Dashboard</NavLink>
                      </div>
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
