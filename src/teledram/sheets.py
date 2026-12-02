"""Google Sheets API v4 reader and row parser for TeleDram."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote

import google.auth
import httpx
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request

SHEETS_READONLY_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"

_SHOW_TRUTHY = {"yes", "y", "true", "1"}
_DAY_INT_RE = re.compile(r"^(?:day\s*)?(\d{1,2})$", re.IGNORECASE)
_DAY_DEC_RE = re.compile(
    r"^(?:(\d{1,2})\s+dec(?:ember)?|dec(?:ember)?\s+(\d{1,2}))(?:\s+\d{4})?$",
    re.IGNORECASE,
)
_DAY_ISO_RE = re.compile(r"^\d{4}-12-(\d{1,2})$")
_SHEET_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class SheetError(RuntimeError):
    """Raised when reading or parsing the Google Sheet fails."""


@dataclass(frozen=True, slots=True)
class DayEntry:
    day: int
    show: bool
    selection: str
    person: str
    tasting_notes: str = ""


def _parse_day_cell(raw: str) -> int:
    text = raw.strip()
    if match := _DAY_INT_RE.match(text):
        day = int(match.group(1))
    elif match := _DAY_DEC_RE.match(text):
        day = int(match.group(1) or match.group(2))
    elif match := _DAY_ISO_RE.match(text):
        day = int(match.group(1))
    else:
        raise SheetError(f"Unable to parse Day value: {raw!r}")

    if not (1 <= day <= 31):
        raise SheetError(f"Day value out of range (1-31): {raw!r}")
    return day


def _parse_show_cell(raw: str) -> bool:
    return raw.strip().lower() in _SHOW_TRUTHY


def _get_cell(row: Sequence[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return str(row[index]).strip()


def parse_sheet_rows(rows: Sequence[Sequence[str]]) -> dict[int, DayEntry]:
    """Parse raw Google Sheets rows into a mapping of December day -> DayEntry.

    Expected header columns (case-insensitive):
      - Show? (optional; defaults to True when column is omitted)
      - Day
      - Selection
      - Person
      - Tasting Notes (optional)
    """
    header_row_idx: int | None = None
    header_map: dict[str, int] = {}

    for idx, row in enumerate(rows):
        if any(str(cell).strip() for cell in row):
            header_row_idx = idx
            header_map = {
                str(cell).strip().lower(): col_idx
                for col_idx, cell in enumerate(row)
                if str(cell).strip()
            }
            break

    if header_row_idx is None:
        raise SheetError("Google Sheet tab is empty.")

    day_col = header_map.get("day")
    selection_col = header_map.get("selection")
    person_col = header_map.get("person")
    show_col = header_map.get("show?")
    if show_col is None:
        show_col = header_map.get("show")
    tasting_notes_col = header_map.get("tasting notes")
    if tasting_notes_col is None:
        tasting_notes_col = header_map.get("tasting_notes")

    missing = [
        name
        for name, col in (
            ("Day", day_col),
            ("Selection", selection_col),
            ("Person", person_col),
        )
        if col is None
    ]
    if missing:
        raise SheetError(
            f"Missing required column header(s): {', '.join(missing)}. "
            f"Found headers: {list(header_map.keys())}"
        )

    entries: dict[int, DayEntry] = {}
    for row_num, row in enumerate(rows[header_row_idx + 1 :], start=header_row_idx + 2):
        if not any(str(cell).strip() for cell in row):
            continue

        day_raw = _get_cell(row, day_col)
        if not day_raw:
            continue

        day = _parse_day_cell(day_raw)
        if day in entries:
            raise SheetError(f"Duplicate entry for Day {day} found on row {row_num}.")

        show = True if show_col is None else _parse_show_cell(_get_cell(row, show_col))
        selection = _get_cell(row, selection_col)
        person = _get_cell(row, person_col)
        tasting_notes = (
            _get_cell(row, tasting_notes_col).replace("\r\n", "\n").replace("\r", "\n")
        )

        entries[day] = DayEntry(
            day=day,
            show=show,
            selection=selection,
            person=person,
            tasting_notes=tasting_notes,
        )

    return entries


def get_entry_for_day(entries: dict[int, DayEntry], day: int) -> DayEntry:
    """Return validated DayEntry for `day`, failing loudly if missing or incomplete when shown."""
    if day not in entries:
        raise SheetError(f"No row found in Google Sheet for December day {day}.")

    entry = entries[day]
    if entry.show:
        if not entry.selection:
            raise SheetError(f"Day {day} has Show?=yes but Selection is empty.")
        if not entry.person:
            raise SheetError(f"Day {day} has Show?=yes but Person is empty.")
    return entry


def _redact_token(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "<REDACTED>")


def _get_access_token() -> str:
    try:
        credentials, _ = google.auth.default(scopes=[SHEETS_READONLY_SCOPE])
        credentials.refresh(Request())
    except GoogleAuthError as exc:
        raise SheetError(f"Google authentication failed: {exc}") from None
    if not credentials.token:
        raise SheetError("Google ADC did not return an OAuth2 access token.")
    return str(credentials.token)


def fetch_sheet_entries(
    sheet_id: str,
    tab_name: str,
    *,
    http_client: httpx.Client | None = None,
    access_token: str | None = None,
    max_attempts: int = 3,
) -> dict[int, DayEntry]:
    """Fetch and parse rows from `tab_name` in the given Google Spreadsheet."""
    if not _SHEET_ID_RE.fullmatch(sheet_id):
        raise SheetError(
            f"Invalid Google Spreadsheet ID {sheet_id!r}: must contain only "
            "letters, digits, '-' and '_'."
        )

    token = access_token or _get_access_token()
    escaped_tab = tab_name.replace("'", "''")
    range_spec = quote(f"'{escaped_tab}'!A:Z", safe="")
    url = f"{SHEETS_API_BASE}/{quote(sheet_id, safe='')}/values/{range_spec}"
    headers = {"Authorization": f"Bearer {token}"}

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)

    try:
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                response = client.get(url, headers=headers)
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < max_attempts:
                    time.sleep(0.5 * attempt)
                    continue
                raise SheetError(
                    f"Network error calling Google Sheets API after {max_attempts} attempts: "
                    f"{_redact_token(str(exc), token)}"
                ) from None
            except httpx.HTTPError as exc:
                raise SheetError(
                    f"HTTP error calling Google Sheets API: {_redact_token(str(exc), token)}"
                ) from None

            if response.status_code in {429, 500, 502, 503, 504} and attempt < max_attempts:
                time.sleep(0.5 * attempt)
                continue

            if response.status_code == 403:
                raise SheetError(
                    f"Permission denied reading tab {tab_name!r} of Google Sheet. "
                    "Ensure the Cloud Run Service Account has Viewer access to the spreadsheet "
                    "and the Google Sheets API is enabled."
                )
            if response.status_code == 404:
                raise SheetError(
                    f"Google Sheet or tab {tab_name!r} not found. "
                    "Verify GOOGLE_SHEET_ID and GOOGLE_SHEET_TAB."
                )
            if response.status_code >= 400:
                raise SheetError(
                    f"Google Sheets API error (HTTP {response.status_code}): "
                    f"{_redact_token(response.text, token)}"
                )

            payload = response.json()
            rows = payload.get("values", [])
            return parse_sheet_rows(rows)

        raise SheetError(f"Failed to fetch Google Sheet: {_redact_token(str(last_exc), token)}")
    finally:
        if owns_client:
            client.close()
