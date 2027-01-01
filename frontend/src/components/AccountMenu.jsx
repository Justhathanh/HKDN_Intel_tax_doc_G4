import React, { useEffect, useRef, useState } from "react";
import { Bell, ChevronDown, LogOut, UserRound } from "lucide-react";
import { apiRequest } from "../services/api";

const notificationTime = value => value ? new Date(value).toLocaleString("vi-VN") : "";

export default function AccountMenu({ me, roleLabels, roleNames, onLogout, locationKey }) {
  const [open, setOpen] = useState(false);
  const [notificationOpen, setNotificationOpen] = useState(false);
  const [notifications, setNotifications] = useState([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [notificationError, setNotificationError] = useState("");
  const root = useRef(null);
  const trigger = useRef(null);
  const isAdmin = me.system_roles?.includes("administrator");
  const displayName = me.display_name?.trim()
    || (isAdmin ? roleLabels.administrator : "")
    || "Tài khoản";

  useEffect(() => {
    setOpen(false);
    setNotificationOpen(false);
  }, [locationKey]);

  useEffect(() => {
    if (!isAdmin) {
      setUnreadCount(0);
      setNotifications([]);
      return undefined;
    }

    let active = true;
    async function refreshCount() {
      try {
        const result = await apiRequest("/admin/notifications/count");
        if (active) setUnreadCount(result.unread_count || 0);
      } catch (error) {
        if (active) setNotificationError(error.message || "Không tải được số thông báo chưa đọc.");
      }
    }

    refreshCount();
    const timer = window.setInterval(refreshCount, 30000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [isAdmin]);

  useEffect(() => {
    if (!isAdmin) return undefined;
    async function refreshAfterMutation() {
      try {
        const count = await apiRequest("/admin/notifications/count");
        setUnreadCount(count.unread_count || 0);
        if (notificationOpen) {
          const result = await apiRequest("/admin/notifications");
          setNotifications(result.items || []);
          setUnreadCount(result.unread_count || 0);
        }
      } catch (error) {
        setNotificationError(error.message || "Không thể cập nhật thông báo.");
      }
    }
    window.addEventListener("app:mutation-success", refreshAfterMutation);
    return () => window.removeEventListener("app:mutation-success", refreshAfterMutation);
  }, [isAdmin, notificationOpen]);

  useEffect(() => {
    if (!open && !notificationOpen) return undefined;
    function outside(event) {
      if (!root.current?.contains(event.target)) {
        setOpen(false);
        setNotificationOpen(false);
      }
    }
    function escape(event) {
      if (event.key === "Escape") {
        setOpen(false);
        setNotificationOpen(false);
        trigger.current?.focus();
      }
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [open, notificationOpen]);

  async function toggleNotifications() {
    if (notificationOpen) {
      setNotificationOpen(false);
      return;
    }
    setOpen(false);
    setNotificationOpen(true);
    setNotificationError("");
    try {
      const result = await apiRequest("/admin/notifications");
      setNotifications(result.items || []);
      setUnreadCount(result.unread_count || 0);
      if (result.unread_count) {
        await apiRequest("/admin/notifications/read-all", { method: "POST" });
        setUnreadCount(0);
        const readAt = new Date().toISOString();
        setNotifications(items => items.map(item => item.read_at ? item : { ...item, read_at: readAt }));
      }
    } catch (error) {
      setNotificationError(error.message || "Không tải được thông báo.");
    }
  }

  return <div className="ux-account" ref={root}>
    {isAdmin && <button
      type="button"
      className="ux-notification-trigger"
      aria-label={`Thông báo${unreadCount ? `, ${unreadCount} chưa đọc` : ""}`}
      aria-expanded={notificationOpen}
      aria-controls="ux-notification-panel"
      onClick={toggleNotifications}
    >
      <Bell size={20} aria-hidden="true"/>
      {unreadCount > 0 && <span className="ux-notification-badge" aria-live="polite">
        {unreadCount > 99 ? "99+" : unreadCount}
      </span>}
    </button>}
    <button type="button" ref={trigger} className="ux-account-trigger secondary" aria-label="Tài khoản cá nhân"
      aria-expanded={open} aria-controls="ux-account-panel" onClick={() => {
        setNotificationOpen(false);
        setOpen(value => !value);
      }}>
      <UserRound size={20} aria-hidden="true"/><span className="ux-account-name">{displayName}</span><ChevronDown size={16} aria-hidden="true"/>
    </button>
    {notificationOpen && <div className="ux-notification-panel" id="ux-notification-panel">
      <h2>Thông báo</h2>
      {notificationError && <div className="notice error" role="alert">{notificationError}</div>}
      {!notifications.length && !notificationError && <p className="empty">Chưa có thông báo.</p>}
      {!!notifications.length && <ul>
        {notifications.map(item => <li key={item.id} className={item.read_at ? "" : "unread"}>
          <strong>{item.title}</strong>
          <p>{item.message}</p>
          <time dateTime={item.created_at}>{notificationTime(item.created_at)}</time>
        </li>)}
      </ul>}
    </div>}
    {open && <div className="ux-account-panel" id="ux-account-panel">
      <h2>{displayName}</h2>
      <dl><dt>Tên hiển thị</dt><dd>{me.display_name?.trim() || "Chưa cập nhật"}</dd><dt>Vai trò</dt><dd>{roleNames.map(role => roleLabels[role] || role).join(", ") || "—"}</dd>
        <dt>Trạng thái</dt><dd>Đã xác thực</dd></dl>
      <button type="button" className="secondary ux-logout" onClick={() => { setOpen(false); onLogout(); }}><LogOut size={16} aria-hidden="true"/> Đăng xuất</button>
    </div>}
  </div>;
}
