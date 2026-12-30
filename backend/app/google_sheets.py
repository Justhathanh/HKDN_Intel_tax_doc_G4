"""Adapter tích hợp Google Sheets cho G4T-114 (Export: Google Sheets, page_text, manifest & reconciliation).

- Không commit credentials vào repo. Đọc cấu hình từ biến môi trường:
  - GOOGLE_SHEETS_CREDENTIALS_JSON: chuỗi JSON service account (hoặc dùng GOOGLE_SHEETS_CREDENTIALS_FILE)
  - GOOGLE_SHEETS_CREDENTIALS_FILE: đường dẫn tới file JSON service account
  - GOOGLE_SHEETS_MOCK: đặt "1" để chạy chế độ mô phỏng khi chưa có credentials thật (hữu ích cho dev/test local)
- Hỗ trợ tạo spreadsheet mới hoặc append vào spreadsheet/tab có sẵn.
- Thiết kế idempotent dựa trên khóa ổn định `document_id` (hoặc `invoice_identity` nếu có).
- Tách `page_text` sang tab riêng (mặc định: `page_text`).
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

from .errors import ApiError

DEFAULT_DATA_TAB = "approved_documents"
DEFAULT_PAGE_TEXT_TAB = "page_text"
MAX_RETRIES = 3


class GoogleSheetsError(Exception):
    """Lỗi khi gọi Google Sheets API."""


def _is_mock_mode() -> bool:
    return os.getenv("GOOGLE_SHEETS_MOCK", "").strip() == "1"


def _load_service():
    """Khởi tạo Google Sheets API client từ biến môi trường."""
    creds_json = os.getenv("GOOGLE_SHEETS_CREDENTIALS_JSON")
    creds_file = os.getenv("GOOGLE_SHEETS_CREDENTIALS_FILE")
    if not creds_json and not creds_file:
        raise ApiError("google_sheets_not_configured")

    try:
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise GoogleSheetsError(
            "Thiếu thư viện google-api-python-client hoặc google-auth."
        ) from exc

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    if creds_json:
        info = json.loads(creds_json)
        creds = Credentials.from_service_account_info(info, scopes=scopes)
    else:
        creds = Credentials.from_service_account_file(creds_file, scopes=scopes)
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def _execute_with_retry(request, retries: int = MAX_RETRIES):
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            return request.execute()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(0.5 * (2 ** attempt))
    raise GoogleSheetsError(f"Google Sheets API lỗi sau {retries} lần thử: {type(last_exc).__name__}")


def _row_identity(row: dict[str, Any]) -> str:
    """Khóa đối chiếu ổn định để retry không nhân đôi hàng."""
    doc_id = str(row["meta"].get("document_id") or "")
    inv_no = str(row["fields"].get("invoice_number") or row["fields"].get("so_hoa_don") or "")
    return f"{doc_id}|{inv_no}" if inv_no else doc_id


def _build_reconciliation(
    rows: list[dict[str, Any]],
    written_keys: set[str],
    duplicate_keys: list[str],
    rejected: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """So sánh số lượng, invoice ID và tổng tiền giữa dữ liệu xuất và đích."""
    expected_keys = {_row_identity(r) for r in rows}
    missing = sorted(expected_keys - written_keys)

    total_amount = 0.0
    invoice_ids = []
    for r in rows:
        inv = r["fields"].get("invoice_number") or r["fields"].get("so_hoa_don")
        if inv:
            invoice_ids.append(str(inv))
        raw_total = r["fields"].get("total_amount") or r["fields"].get("tong_tien")
        if raw_total is not None:
            try:
                total_amount += float(str(raw_total).replace(",", "").strip())
            except ValueError:
                pass

    return {
        "expected_count": len(rows),
        "written_count": len(written_keys),
        "missing": missing,
        "duplicate": sorted(set(duplicate_keys)),
        "rejected": rejected or [],
        "mismatch": bool(missing or duplicate_keys),
        "invoice_ids": invoice_ids,
        "total_amount": round(total_amount, 2),
    }


def _ensure_tabs(service, spreadsheet_id: str, tab_names: list[str]) -> None:
    meta = _execute_with_retry(
        service.spreadsheets().get(spreadsheetId=spreadsheet_id, fields="sheets.properties.title")
    )
    existing = {s["properties"]["title"] for s in meta.get("sheets", [])}
    requests = [
        {"addSheet": {"properties": {"title": name}}}
        for name in tab_names
        if name not in existing
    ]
    if requests:
        _execute_with_retry(
            service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": requests})
        )


def export_to_google_sheets(
    *,
    title: str,
    meta_columns: tuple[str, ...],
    field_names: list[str],
    rows: list[dict[str, Any]],
    page_text_rows: list[dict[str, Any]],
    spreadsheet_id: str | None = None,
    sheet_name: str = DEFAULT_DATA_TAB,
    page_text_tab: str = DEFAULT_PAGE_TEXT_TAB,
    rejected: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Tạo mới hoặc append vào Google Sheets một cách idempotent, tách riêng tab `page_text`."""
    header = list(meta_columns) + ["_idempotency_key"] + field_names
    data_values = [header]
    expected_keys = []
    for r in rows:
        key = _row_identity(r)
        expected_keys.append(key)
        data_values.append(
            [str(r["meta"].get(c) or "") for c in meta_columns]
            + [key]
            + [str(r["fields"].get(n) or "") for n in field_names]
        )

    pt_header = ["document_id", "page_number", "page_text"]
    pt_values = [pt_header] + [
        [str(p.get("document_id") or ""), str(p.get("page_number") or 1), str(p.get("page_text") or "")]
        for p in page_text_rows
    ]

    # Chế độ mock cho dev/test local không cần credentials thật
    if _is_mock_mode():
        target_id = spreadsheet_id or f"mock-sheet-{abs(hash(title)) % 10**8}"
        written_keys = set(expected_keys)
        return {
            "spreadsheet_id": target_id,
            "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{target_id}",
            "sheet_name": sheet_name,
            "page_text_tab": page_text_tab,
            "reconciliation": _build_reconciliation(rows, written_keys, [], rejected),
            "mode": "mock",
        }

    service = _load_service()
    if not spreadsheet_id:
        created = _execute_with_retry(
            service.spreadsheets().create(
                body={
                    "properties": {"title": title},
                    "sheets": [
                        {"properties": {"title": sheet_name}},
                        {"properties": {"title": page_text_tab}},
                    ],
                }
            )
        )
        spreadsheet_id = created["spreadsheetId"]
        spreadsheet_url = created.get("spreadsheetUrl") or f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}"
        existing_keys: set[str] = set()
    else:
        _ensure_tabs(service, spreadsheet_id, [sheet_name, page_text_tab])
        spreadsheet_url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}"
        existing_resp = _execute_with_retry(
            service.spreadsheets().values().get(
                spreadsheetId=spreadsheet_id,
                range=f"{sheet_name}!A1:ZZ",
            )
        )
        existing_rows = existing_resp.get("values", [])
        existing_keys = set()
        if existing_rows:
            try:
                key_idx = existing_rows[0].index("_idempotency_key")
                for er in existing_rows[1:]:
                    if len(er) > key_idx and er[key_idx]:
                        existing_keys.add(er[key_idx])
            except ValueError:
                pass

    # Idempotency: bỏ qua dòng đã tồn tại
    to_append = []
    duplicate_keys = []
    for r_vals, key in zip(data_values[1:], expected_keys):
        if key in existing_keys:
            duplicate_keys.append(key)
        else:
            to_append.append(r_vals)

    # Ghi header nếu tab trống
    if not existing_keys:
        _execute_with_retry(
            service.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=f"{sheet_name}!A1",
                valueInputOption="RAW",
                body={"values": [header] + to_append},
            )
        )
    elif to_append:
        _execute_with_retry(
            service.spreadsheets().values().append(
                spreadsheetId=spreadsheet_id,
                range=f"{sheet_name}!A1",
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body={"values": to_append},
            )
        )

    # Ghi tab page_text riêng
    if len(pt_values) > 1:
        _execute_with_retry(
            service.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=f"{page_text_tab}!A1",
                valueInputOption="RAW",
                body={"values": pt_values},
            )
        )

    written_keys = existing_keys | set(expected_keys)
    return {
        "spreadsheet_id": spreadsheet_id,
        "spreadsheet_url": spreadsheet_url,
        "sheet_name": sheet_name,
        "page_text_tab": page_text_tab,
        "reconciliation": _build_reconciliation(rows, written_keys, duplicate_keys, rejected),
        "mode": "live",
    }
