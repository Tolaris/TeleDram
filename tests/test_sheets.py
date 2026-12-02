"""Tests for teledram.sheets."""

from __future__ import annotations

import httpx
import pytest

from teledram.sheets import SheetError, fetch_sheet_entries, get_entry_for_day, parse_sheet_rows


def test_parse_sheet_rows_matches_day_test_schema() -> None:
    rows = [
        ["Show?", "Day", "Selection", "Person"],
        ["yes", "1", "Test Whiskey Day 1", "Zoë"],
        ["yes", "2", "Test Whiskey Day 2", "Mango"],
        ["no", "3", "Secret Dram", "Alex"],
        ["", "4", "Not Ready Yet", "Sam"],
    ]
    entries = parse_sheet_rows(rows)
    assert len(entries) == 4
    assert entries[1].show is True
    assert entries[1].selection == "Test Whiskey Day 1"
    assert entries[1].person == "Zoë"
    assert entries[2].person == "Mango"
    assert entries[3].show is False
    assert entries[4].show is False


def test_parse_sheet_rows_without_show_column_defaults_true() -> None:
    rows = [
        ["Day", "Selection", "Person", "Notes"],
        ["Day 12", "Lagavulin 16", "Jamie", "Peaty!"],
    ]
    entries = parse_sheet_rows(rows)
    assert entries[12].show is True
    assert entries[12].selection == "Lagavulin 16"
    assert entries[12].person == "Jamie"


def test_get_entry_for_day_validates_non_empty_when_shown() -> None:
    rows = [
        ["Show?", "Day", "Selection", "Person"],
        ["yes", "5", "", "Zoë"],
        ["no", "6", "", ""],
    ]
    entries = parse_sheet_rows(rows)

    with pytest.raises(SheetError, match="Selection is empty"):
        get_entry_for_day(entries, 5)

    # Hidden rows are allowed to have empty fields because they will be skipped
    entry_6 = get_entry_for_day(entries, 6)
    assert entry_6.show is False

    with pytest.raises(SheetError, match="No row found"):
        get_entry_for_day(entries, 9)


def test_parse_sheet_rows_rejects_duplicate_days() -> None:
    rows = [
        ["Show?", "Day", "Selection", "Person"],
        ["yes", "1", "Dram A", "Alice"],
        ["yes", "1", "Dram B", "Bob"],
    ]
    with pytest.raises(SheetError, match="Duplicate entry for Day 1"):
        parse_sheet_rows(rows)


def test_fetch_sheet_entries_http_call() -> None:
    captured_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        assert request.headers["Authorization"] == "Bearer fake-token"
        return httpx.Response(
            200,
            json={
                "values": [
                    ["Show?", "Day", "Selection", "Person"],
                    ["yes", "12", "Springbank 15", "Zoë"],
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    entries = fetch_sheet_entries(
        "sheet-xyz",
        "Day Test",
        http_client=client,
        access_token="fake-token",
    )
    assert entries[12].selection == "Springbank 15"
    assert entries[12].person == "Zoë"
    assert "sheet-xyz" in captured_urls[0]
    assert "Day%20Test" in captured_urls[0]


def test_fetch_sheet_entries_handles_403() -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(403, text="Forbidden"))
    )
    with pytest.raises(SheetError, match="Permission denied"):
        fetch_sheet_entries(
            "sheet-xyz",
            "Day",
            http_client=client,
            access_token="fake-token",
        )


def test_fetch_sheet_entries_rejects_invalid_sheet_id() -> None:
    with pytest.raises(SheetError, match="Invalid Google Spreadsheet ID"):
        fetch_sheet_entries("../escape", "Day", access_token="fake-token")


def test_fetch_sheet_entries_wraps_google_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.auth.exceptions import GoogleAuthError

    def boom(*args: object, **kwargs: object) -> object:
        raise GoogleAuthError("no ADC credentials found")

    monkeypatch.setattr("teledram.sheets.google.auth.default", boom)
    with pytest.raises(SheetError, match="Google authentication failed"):
        fetch_sheet_entries("sheet-xyz", "Day")


def test_fetch_sheet_entries_redacts_bearer_token_on_http_error() -> None:
    secret_token = "ya29.SUPER_SECRET_OAUTH_TOKEN"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects(f"redirected with {secret_token}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(SheetError) as exc_info:
        fetch_sheet_entries(
            "sheet-xyz",
            "Day",
            http_client=client,
            access_token=secret_token,
            max_attempts=1,
        )

    assert secret_token not in str(exc_info.value)
    assert "<REDACTED>" in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_parse_sheet_rows_reads_optional_tasting_notes() -> None:
    rows = [
        ["Show?", "Day", "Selection", "Person", "Tasting Notes"],
        ["yes", "1", "Talisker 10", "Zoë", "Colour: Gold.\r\nNose: Smoke.\nPalate: Pepper."],
        ["yes", "2", "Ardbeg 10", "Mango"],
    ]
    entries = parse_sheet_rows(rows)
    assert entries[1].tasting_notes == "Colour: Gold.\nNose: Smoke.\nPalate: Pepper."
    assert entries[2].tasting_notes == ""
