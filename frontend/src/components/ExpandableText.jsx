import React, { useState } from "react";

export default function ExpandableText({ children, limit = 100 }) {
  const [expanded, setExpanded] = useState(false);
  if (typeof children !== "string" && typeof children !== "number") return children;
  const text = String(children);
  if (text.length <= limit) return children;

  return (
    <span className="expandable-text">
      <span>{expanded ? text : `${text.slice(0, limit).trimEnd()}…`}</span>
      <button type="button" className="expandable-text-toggle" aria-expanded={expanded}
        onClick={() => setExpanded(value => !value)}>
        {expanded ? "Thu gọn" : "Xem thêm"}
      </button>
    </span>
  );
}
