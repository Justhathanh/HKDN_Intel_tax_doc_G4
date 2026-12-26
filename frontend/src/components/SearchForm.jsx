import React, { useEffect, useState } from "react";
import { Search, X } from "lucide-react";

// Draft input is separate from applied filters. Enter or the button submits.
export default function SearchForm({ value, onSearch, placeholder = "Nhập từ khóa…", label = "Tìm kiếm", disabled = false, scope }) {
  const [draft, setDraft] = useState(value || "");
  useEffect(() => { setDraft(value || ""); }, [value]);
  return <div className="ux-search-control">
    <form className="ux-search" role="search" aria-label={label} onSubmit={event => {
      event.preventDefault();
      if (!disabled) onSearch(draft.trim());
    }}>
      <input type="search" aria-label={label} placeholder={placeholder} value={draft}
        disabled={disabled} onChange={event => setDraft(event.target.value)} />
      <button type="submit" disabled={disabled}><Search size={16} aria-hidden="true" /> Tìm kiếm</button>
      {(draft || value) && <button type="button" className="secondary ux-clear-search" aria-label="Xóa tìm kiếm"
        disabled={disabled} onClick={() => { setDraft(""); onSearch(""); }}><X size={16} aria-hidden="true" /></button>}
    </form>
    {scope && <small className="ux-search-scope">{scope}</small>}
  </div>;
}
