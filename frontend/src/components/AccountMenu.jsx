import React, { useEffect, useRef, useState } from "react";
import { ChevronDown, LogOut, UserRound } from "lucide-react";

export default function AccountMenu({ me, roleLabels, roleNames, onLogout, locationKey }) {
  const [open, setOpen] = useState(false);
  const root = useRef(null);
  const trigger = useRef(null);
  useEffect(() => { setOpen(false); }, [locationKey]);
  useEffect(() => {
    if (!open) return;
    function outside(event) { if (!root.current?.contains(event.target)) setOpen(false); }
    function escape(event) { if (event.key === "Escape") { setOpen(false); trigger.current?.focus(); } }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("pointerdown", outside); document.removeEventListener("keydown", escape); };
  }, [open]);
  return <div className="ux-account" ref={root}>
    <button type="button" ref={trigger} className="ux-account-trigger secondary" aria-label="Tài khoản cá nhân"
      aria-expanded={open} aria-controls="ux-account-panel" onClick={() => setOpen(value => !value)}>
      <UserRound size={20} aria-hidden="true"/><span className="ux-account-name">{me.user_id}</span><ChevronDown size={16} aria-hidden="true"/>
    </button>
    {open && <div className="ux-account-panel" id="ux-account-panel">
      <h2>Thông tin cá nhân</h2>
      <dl><dt>Tài khoản</dt><dd>{me.user_id}</dd><dt>Vai trò</dt><dd>{roleNames.map(role => roleLabels[role] || role).join(", ") || "—"}</dd>
        <dt>Trạng thái</dt><dd>Đã xác thực</dd></dl>
      <button type="button" className="secondary ux-logout" onClick={() => { setOpen(false); onLogout(); }}><LogOut size={16} aria-hidden="true"/> Đăng xuất</button>
    </div>}
  </div>;
}
