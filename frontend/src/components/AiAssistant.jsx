import React, { useEffect, useRef, useState } from "react";
import { Bot, Send, Sparkles, X } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { apiRequest } from "../services/api";

export default function AiAssistant() {
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState("");
  const [messages, setMessages] = useState([]);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef(null);

  useEffect(() => {
    if (open) setTimeout(() => inputRef.current?.focus(), 50);
  }, [open]);

  async function submit(event) {
    event.preventDefault();
    const text = message.trim();
    if (!text || busy) return;
    setMessage("");
    setMessages(items => [...items, { role: "user", text }]);
    setBusy(true);
    try {
      const result = await apiRequest("/ai/chat", {
        method: "POST",
        body: JSON.stringify({ message: text }),
      });
      setMessages(items => [...items, {
        role: "assistant",
        text: result.answer,
        results: result.results || [],
        denied: !!result.denied_topics?.length,
      }]);
    } catch (error) {
      setMessages(items => [...items, {
        role: "assistant",
        text: error.message || "Trợ lý AI chưa thể phản hồi.",
      }]);
    } finally {
      setBusy(false);
    }
  }

  function openResult(result) {
    navigate(result.route);
    setOpen(false);
  }

  return (
    <div className="ai-assistant">
      {open && <section className="ai-assistant-panel" aria-label="Trợ lý AI THTAX">
        <header>
          <div>
            <span className="ai-assistant-avatar"><Sparkles size={18} /></span>
            <div><strong>Trợ lý THTAX</strong><small>Tìm khách hàng và chứng từ</small></div>
          </div>
          <button type="button" aria-label="Đóng trợ lý AI" onClick={() => setOpen(false)}><X size={18} /></button>
        </header>
        <div className="ai-assistant-messages" aria-live="polite">
          {!messages.length && <div className="ai-assistant-welcome">
            <Bot size={24} />
            <strong>Tôi có thể giúp gì?</strong>
            <p>Ví dụ: “Tìm khách hàng Công ty ABC” hoặc “Tìm chứng từ hóa đơn 2026”.</p>
          </div>}
          {messages.map((item, index) => <div key={`${item.role}-${index}`} className={`ai-assistant-message ${item.role}${item.denied ? " denied" : ""}`}>
            <p>{item.text}</p>
            {!!item.results?.length && <div className="ai-assistant-results">
              {item.results.map(result => <button type="button" key={`${result.kind}-${result.target_id}`}
                onClick={() => openResult(result)}>
                <strong>{result.label}</strong>
                <small>{result.kind === "client" ? "Mở khách hàng" : "Mở chứng từ"}</small>
              </button>)}
            </div>}
          </div>)}
          {busy && <div className="ai-assistant-message assistant"><p>Đang tìm và trả lời…</p></div>}
        </div>
        <form onSubmit={submit}>
          <input ref={inputRef} value={message} maxLength={2000} disabled={busy}
            onChange={event => setMessage(event.target.value)}
            placeholder="Nhập câu hỏi..." aria-label="Câu hỏi cho trợ lý AI" />
          <button type="submit" disabled={busy || !message.trim()} aria-label="Gửi câu hỏi"><Send size={17} /></button>
        </form>
      </section>}
      <button type="button" className="ai-assistant-trigger" aria-label="Mở trợ lý AI"
        aria-expanded={open} onClick={() => setOpen(value => !value)}>
        {open ? <X size={22} /> : <Sparkles size={22} />}
      </button>
    </div>
  );
}
