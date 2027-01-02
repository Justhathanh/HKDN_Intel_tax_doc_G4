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
from collections import Counter
from decimal import Decimal, InvalidOperation
from uuid import uuid4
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

    scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive.file"]
    if creds_json:
        info = json.loads(creds_json)
        creds = Credentials.from_service_account_info(info, scopes=scopes)
    else:
        creds = Credentials.from_service_account_file(creds_file, scopes=scopes)
    return (build("sheets", "v4", credentials=creds, cache_discovery=False),
            build("drive", "v3", credentials=creds, cache_discovery=False))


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


def _text(value) -> str:
    return "" if value is None else str(value)


def _row_identity(row: dict[str, Any]) -> str:
    return _text(row["meta"]["document_id"])


def _a1(tab: str, cells: str) -> str:
    return "'" + tab.replace("'", "''") + "'!" + cells


def _ensure_tabs(service, spreadsheet_id: str, tab_names: list[str]) -> None:
    meta = _execute_with_retry(service.spreadsheets().get(spreadsheetId=spreadsheet_id, fields="sheets.properties.title"))
    existing = {s["properties"]["title"] for s in meta.get("sheets", [])}
    requests = [{"addSheet": {"properties": {"title": name}}} for name in tab_names if name not in existing]
    if requests:
        _execute_with_retry(service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": requests}), retries=1)


# Mock mode never contacts Google or provides a fake openable Google URL.
# Its state is only for local testing, not production storage.
_MOCK_TABS: dict[tuple[str, str], list[list[str]]] = {}


def _read_tab(service, spreadsheet_id: str, tab: str) -> list[list[str]]:
    if service is None:
        return [row.copy() for row in _MOCK_TABS.get((spreadsheet_id, tab), [])]
    response = _execute_with_retry(service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range="'" + tab.replace("'", "''") + "'", valueRenderOption="UNFORMATTED_VALUE"))
    return [[_text(cell) for cell in row] for row in response.get("values", [])]


def _ensure_capacity(service, spreadsheet_id: str, tab: str, rows: int, columns: int) -> None:
    metadata = _execute_with_retry(service.spreadsheets().get(spreadsheetId=spreadsheet_id,
        fields="sheets.properties(sheetId,title,gridProperties)"))
    properties = next(item["properties"] for item in metadata["sheets"] if item["properties"]["title"] == tab)
    grid = properties["gridProperties"]
    row_count, col_count = max(rows, grid["rowCount"]), max(columns, grid["columnCount"])
    if row_count != grid["rowCount"] or col_count != grid["columnCount"]:
        _execute_with_retry(service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": [
            {"updateSheetProperties": {"properties": {"sheetId": properties["sheetId"],
                "gridProperties": {"rowCount": row_count, "columnCount": col_count}},
                "fields": "gridProperties(rowCount,columnCount)"}}]}))


def _write_rows(service, spreadsheet_id: str, tab: str, start: int, rows: list[list[str]]) -> None:
    if not rows:
        return
    if service is None:
        existing = _MOCK_TABS.setdefault((spreadsheet_id, tab), [])
        while len(existing) < start - 1:
            existing.append([])
        for i, row in enumerate(rows, start - 1):
            if i < len(existing):
                existing[i] = row.copy()
            else:
                existing.append(row.copy())
        return
    _ensure_capacity(service, spreadsheet_id, tab, start + len(rows) - 1, max(len(row) for row in rows))
    # Fixed range updates are retry-safe. Blind append may duplicate rows on ambiguous failures.
    _execute_with_retry(service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id, range=_a1(tab, f"A{start}"), valueInputOption="RAW",
        body={"values": rows}))


def _records(header, rows):
    return [{col: _text(row[i]) if i < len(row) else "" for i, col in enumerate(header)} for row in rows]


def _sync_tab(service, spreadsheet_id: str, tab: str, columns: list[str], records: list[dict]):
    current = _read_tab(service, spreadsheet_id, tab)
    old_header = current[0] if current else []
    key_column = "_idempotency_key"
    if old_header and (key_column not in old_header or len(set(old_header)) != len(old_header)
                       or not set(columns[:1]).issubset(old_header)):
        raise GoogleSheetsError("Existing tab has an incompatible header")
    header = old_header + [name for name in columns if name not in old_header]
    if len(header) > 702:
        raise GoogleSheetsError("Too many export columns")
    existing = _records(header, current[1:]) if current else []
    by_key = {row[key_column]: row for row in existing if row[key_column]}
    expected = {record[key_column]: record for record in records}
    already = sorted(set(by_key) & set(expected))
    additions = [[_text(record.get(col)) for col in header] for key, record in expected.items() if key not in by_key]
    if header != old_header:
        _write_rows(service, spreadsheet_id, tab, 1, [header])
    if additions:
        _write_rows(service, spreadsheet_id, tab, len(current) + 1 if current else 2, additions)
    # Compare actual readback, including exact values and duplicate keys, not assumed writes.
    after = _read_tab(service, spreadsheet_id, tab)
    actual = _records(after[0], after[1:]) if after else []
    counts = Counter(row.get(key_column) for row in actual if row.get(key_column) in expected)
    present = {row[key_column]: row for row in actual if row.get(key_column) in expected}
    duplicate = sorted(key for key, count in counts.items() if count > 1)
    missing = sorted(set(expected) - set(present))
    different = sorted(key for key in present if any(present[key].get(col, "") != _text(value)
                                                       for col, value in expected[key].items()))
    return {"expected_count": len(expected), "written_count": len(present), "missing": missing,
            "duplicate": duplicate, "different": different, "already_present": already,
            "mismatch": bool(missing or duplicate or different)}, present


def _amount(records):
    value = Decimal("0")
    unknown = 0
    for record in records:
        raw = record.get("gross_total")
        if raw is None or raw == "":
            unknown += 1
            continue
        try:
            amount = Decimal(str(raw))
            if not amount.is_finite():
                raise InvalidOperation
            value += amount
        except InvalidOperation:
            unknown += 1
    return str(value), unknown


def export_to_google_sheets(*, title: str, meta_columns: tuple[str, ...], field_names: list[str], rows: list[dict[str, Any]],
                            page_text_rows: list[dict[str, Any]], spreadsheet_id: str | None = None,
                            sheet_name: str = DEFAULT_DATA_TAB, page_text_tab: str = DEFAULT_PAGE_TEXT_TAB,
                            rejected: list[dict[str, Any]] | None = None, user_id: str | None = None,
                            oauth_credentials=None) -> dict[str, Any]:
    mock = _is_mock_mode()
    recipient = None
    if mock:
        service = drive = None
    elif oauth_credentials is not None:
        from googleapiclient.discovery import build
        service = build("sheets", "v4", credentials=oauth_credentials, cache_discovery=False)
        drive = None
    else:
        try:
            recipient = json.loads(os.getenv("GOOGLE_SHEETS_USER_EMAILS_JSON", "{}" )).get(user_id)
        except (ValueError, AttributeError):
            raise ApiError("google_sheets_not_configured") from None
        if not isinstance(recipient, str) or "@" not in recipient:
            raise ApiError("google_sheets_not_configured")
        service, drive = _load_service()
    is_new = not spreadsheet_id
    if not spreadsheet_id:
        if mock:
            spreadsheet_id = "mock-" + uuid4().hex
        else:
            # Never retry creation blindly: an ambiguous response could leave extra spreadsheets.
            created = _execute_with_retry(service.spreadsheets().create(body={"properties": {"title": title},
                "sheets": [{"properties": {"title": sheet_name}}, {"properties": {"title": page_text_tab}}]}), retries=1)
            spreadsheet_id = created["spreadsheetId"]
    elif service is not None:
        _ensure_tabs(service, spreadsheet_id, [sheet_name, page_text_tab])
    data_records = [{**{col: _text(r["meta"].get(col)) for col in meta_columns},
                     "_idempotency_key": _row_identity(r),
                     **{name: _text(r["fields"].get(name)) for name in field_names}} for r in rows]
    data_recon, actual = _sync_tab(service, spreadsheet_id, sheet_name,
                                  [*meta_columns, "_idempotency_key", *field_names], data_records)
    page_records = []
    occurrences = Counter()
    for r in page_text_rows:
        doc, number = _text(r["document_id"]), _text(r["page_number"])
        text = _text(r["page_text"])
        occurrences[(doc, number)] += 1
        for chunk, start in enumerate(range(0, max(1, len(text)), 24000), 1):
            page_records.append({"document_id": doc, "page_number": number,
                                 "segment": str(chunk), "page_text": text[start:start + 24000],
                                 "_idempotency_key": f"{doc}:{number}:{occurrences[(doc, number)]}:{chunk}"})
    page_recon, _ = _sync_tab(service, spreadsheet_id, page_text_tab,
                              ["document_id", "page_number", "segment", "page_text", "_idempotency_key"], page_records)
    expected_amount, unknown_amount = _amount(data_records)
    actual_amount, unknown_actual = _amount(actual.values())
    data_recon.update({"rejected": rejected or [], "invoice_ids": [r["invoice_number"] for r in data_records if r.get("invoice_number")],
                       "total_amount": expected_amount, "written_total_amount": actual_amount,
                       "unknown_amount_count": unknown_amount, "page_text": page_recon,
                       "mismatch": data_recon["mismatch"] or page_recon["mismatch"] or expected_amount != actual_amount or unknown_amount != unknown_actual})
    if not mock and oauth_credentials is None and is_new and not data_recon["mismatch"]:
        # Only share with the operator-configured Google identity of the authenticated requester.
        # No public links or user-supplied recipient; grant only after readback succeeds.
        _execute_with_retry(drive.permissions().create(fileId=spreadsheet_id,
            body={"type": "user", "role": "writer", "emailAddress": recipient},
            sendNotificationEmail=False), retries=1)
    return {"spreadsheet_id": spreadsheet_id,
            "spreadsheet_url": None if mock or data_recon["mismatch"] else f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}",
            "sheet_name": sheet_name, "page_text_tab": page_text_tab, "reconciliation": data_recon,
            "mode": "mock" if mock else "live"}
