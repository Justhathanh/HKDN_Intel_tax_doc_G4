import React, { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";

const pageSizes = [10, 20, 25, 50, 100];

export function useTablePagination(items, resetKey) {
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(50);
  const total = items.length;
  const lastOffset = total ? Math.floor((total - 1) / limit) * limit : 0;
  const pageOffset = Math.min(offset, lastOffset);

  useEffect(() => {
    setOffset(0);
  }, [resetKey]);

  return {
    items: items.slice(pageOffset, pageOffset + limit),
    total,
    offset: pageOffset,
    limit,
    setOffset,
    setLimit: (value) => {
      setLimit(Number(value));
      setOffset(0);
    },
  };
}

export default function TablePagination({
  total,
  offset,
  limit,
  onPageChange,
  onPageSizeChange,
  disabled = false,
}) {
  const start = total ? offset + 1 : 0;
  const end = Math.min(offset + limit, total);

  return (
    <div className="table-pagination" aria-label="Phân trang bảng">
      <span className="table-pagination-total">Tổng số: {total} bản ghi</span>
      <div className="table-pagination-controls">
        <label>
          <span>Số bản ghi/trang</span>
          <select
            value={limit}
            onChange={(event) => onPageSizeChange(Number(event.target.value))}
            disabled={disabled}
          >
            {pageSizes.map((size) => (
              <option key={size} value={size}>{size}</option>
            ))}
          </select>
        </label>
        <span className="table-pagination-range">{start} - {end} bản ghi</span>
        <button
          type="button"
          className="secondary table-pagination-button"
          aria-label="Trang trước"
          disabled={disabled || offset === 0}
          onClick={() => onPageChange(Math.max(0, offset - limit))}
        >
          <ChevronLeft size={17} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="secondary table-pagination-button"
          aria-label="Trang sau"
          disabled={disabled || offset + limit >= total}
          onClick={() => onPageChange(offset + limit)}
        >
          <ChevronRight size={17} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}
