"""End-to-end orchestration tests for teledram.main."""

from __future__ import annotations

import json
from datetime import date, datetime

import httpx
import pytest

from teledram.config import LONDON_TZ, Config
from teledram.facts import select_fact
from teledram.main import run
from teledram.sheets import DayEntry
from teledram.telegram import TelegramClient


def _make_mock_telegram(sent: list[dict[str, object]]) -> TelegramClient:
    counter = {"id": 100}

    def handler(request: httpx.Request) -> httpx.Response:
        counter["id"] += 1
        sent.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": counter["id"]}})

    return TelegramClient(
        "123:token",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_run_posts_selection_and_fact_on_december_day() -> None:
    sent: list[dict[str, object]] = []
    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token="123:token",
        channel_id="-100prod",
    )
    entries = {
        1: DayEntry(day=1, show=True, selection="Talisker 10", person="Zoë"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 1, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: _make_mock_telegram(sent),
    )

    assert exit_code == 0
    assert len(sent) == 2
    assert sent[0]["chat_id"] == "-100prod"
    assert sent[0]["parse_mode"] == "HTML"
    assert (
        sent[0]["text"]
        == "Selection for day 1: <tg-spoiler>Talisker 10, by Zoë</tg-spoiler>!"
    )
    assert "parse_mode" not in sent[1]
    assert sent[1]["text"] == select_fact(2026, 1).text


def test_run_skips_when_show_gate_is_false() -> None:
    sent: list[dict[str, object]] = []
    config = Config(
        env="test",
        sheet_id="sheet-id",
        sheet_tab="Day Test",
        bot_token="123:token",
        channel_id="-100test",
    )
    entries = {
        2: DayEntry(day=2, show=False, selection="Hidden Dram", person="Mango"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 2, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: _make_mock_telegram(sent),
    )

    assert exit_code == 0
    assert sent == []


def test_run_skips_outside_december_without_test_date() -> None:
    sheet_called = False
    sent: list[dict[str, object]] = []

    def fake_fetch(sid: str, tab: str) -> dict[int, DayEntry]:
        nonlocal sheet_called
        sheet_called = True
        return {}

    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token="123:token",
        channel_id="-100prod",
    )

    exit_code = run(
        config,
        now=datetime(2026, 11, 29, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=fake_fetch,
        telegram_client_factory=lambda _: _make_mock_telegram(sent),
    )

    assert exit_code == 0
    assert sheet_called is False
    assert sent == []


def test_run_test_mode_posts_simulated_dec_12_on_nov_29() -> None:
    sent: list[dict[str, object]] = []
    fetched_tabs: list[str] = []

    def fake_fetch(sid: str, tab: str) -> dict[int, DayEntry]:
        fetched_tabs.append(tab)
        return {
            12: DayEntry(day=12, show=True, selection="Test Whiskey Day 12", person="Mango"),
        }

    config = Config(
        env="test",
        sheet_id="sheet-id",
        sheet_tab="Day Test",
        bot_token="123:token",
        channel_id="-100channel",
        thread_id=987,
        test_date=date(2026, 12, 12),
    )

    exit_code = run(
        config,
        now=datetime(2026, 11, 29, 15, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=fake_fetch,
        telegram_client_factory=lambda _: _make_mock_telegram(sent),
    )

    assert exit_code == 0
    assert fetched_tabs == ["Day Test"]
    assert len(sent) == 2
    assert sent[0]["message_thread_id"] == 987
    assert sent[1]["message_thread_id"] == 987
    assert (
        sent[0]["text"]
        == "Selection for day 12: <tg-spoiler>Test Whiskey Day 12, by Mango</tg-spoiler>!"
    )
    assert sent[1]["text"] == select_fact(2026, 12).text


def test_run_dry_run_does_not_call_telegram(capsys: pytest.CaptureFixture[str]) -> None:
    config = Config(
        env="test",
        sheet_id="sheet-id",
        sheet_tab="Day Test",
        bot_token=None,
        channel_id=None,
        test_date=date(2026, 12, 1),
        dry_run=True,
    )
    entries = {
        1: DayEntry(day=1, show=True, selection="Test Whiskey Day 1", person="Zoë"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 11, 29, 15, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
    )

    assert exit_code == 0
    logged = json.loads(capsys.readouterr().out.strip())
    assert logged["dry_run"] is True
    assert logged["test_mode"] is True
    assert "<tg-spoiler>Test Whiskey Day 1, by Zoë</tg-spoiler>" in logged["message_1_html"]


def test_main_redacts_bot_token_on_unexpected_exception(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from teledram.main import main

    secret = "777777:UNEXPECTED_SECRET_TOKEN"
    monkeypatch.setenv("GOOGLE_SHEET_ID", "sheet-id")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", secret)
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "-100prod")

    def boom(_: Config) -> int:
        raise RuntimeError(f"boom while calling /bot{secret}/sendMessage")

    monkeypatch.setattr("teledram.main.run", boom)

    exit_code = main([])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert secret not in captured.out
    assert secret not in captured.err
    logged = json.loads(captured.out.strip())
    assert logged["severity"] == "ERROR"
    assert logged["error_type"] == "RuntimeError"
    assert "<REDACTED>" in logged["message"]


def test_run_posts_compact_log_message_when_configured() -> None:
    sent: list[dict[str, object]] = []
    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token="123:token",
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
    )
    entries = {
        1: DayEntry(day=1, show=True, selection="Talisker 10", person="Zoë"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 1, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: _make_mock_telegram(sent),
    )

    assert exit_code == 0
    assert len(sent) == 3
    assert sent[0]["chat_id"] == "-100prod"
    assert sent[0]["message_thread_id"] == 100
    assert sent[1]["chat_id"] == "-100prod"
    assert sent[1]["message_thread_id"] == 100
    assert sent[2] == {
        "chat_id": "-100prod",
        "text": "Day 1: <tg-spoiler>Talisker 10, by Zoë</tg-spoiler>",
        "parse_mode": "HTML",
        "message_thread_id": 300,
        "link_preview_options": {"is_disabled": True},
    }


def test_run_dry_run_includes_log_preview_when_configured(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token=None,
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
        test_date=date(2026, 12, 1),
        dry_run=True,
    )
    entries = {
        1: DayEntry(day=1, show=True, selection="Talisker 10", person="Zoë"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 11, 30, 15, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
    )

    assert exit_code == 0
    logged = json.loads(capsys.readouterr().out.strip())
    assert logged["log_channel_id"] == "-100prod"
    assert logged["log_thread_id"] == 300
    assert logged["log_message_html"] == "Day 1: <tg-spoiler>Talisker 10, by Zoë</tg-spoiler>"


def test_run_unspoilers_previous_day_log_before_posting_today() -> None:
    from teledram.cloudlog import PreviousLogRecord

    calls: list[tuple[str, dict[str, object]]] = []
    counter = {"id": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8"))
        calls.append((method, payload))
        counter["id"] += 1
        return httpx.Response(200, json={"ok": True, "result": {"message_id": counter["id"]}})

    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token="123:token",
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
    )
    entries = {
        1: DayEntry(day=1, show=True, selection="Talisker 10", person="Zoë"),
        2: DayEntry(day=2, show=True, selection="Ardbeg Uigeadail", person="Mango"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 2, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=1, target_date=date(2026, 12, 1), message_id=150
        ),
    )

    assert exit_code == 0
    assert [method for method, _ in calls] == [
        "sendMessage",
        "sendMessage",
        "editMessageText",
        "sendMessage",
    ]
    assert calls[2][1] == {
        "chat_id": "-100prod",
        "message_id": 150,
        "text": "Day 1: Talisker 10, by Zoë",
        "link_preview_options": {"is_disabled": True},
    }
    assert calls[3][1] == {
        "chat_id": "-100prod",
        "text": "Day 2: <tg-spoiler>Ardbeg Uigeadail, by Mango</tg-spoiler>",
        "parse_mode": "HTML",
        "message_thread_id": 300,
        "link_preview_options": {"is_disabled": True},
    }


def test_run_skips_unspoiler_when_previous_log_not_found_and_still_posts_today() -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    counter = {"id": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        calls.append((method, json.loads(request.content.decode("utf-8"))))
        counter["id"] += 1
        return httpx.Response(200, json={"ok": True, "result": {"message_id": counter["id"]}})

    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token="123:token",
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
    )
    entries = {
        2: DayEntry(day=2, show=True, selection="Ardbeg Uigeadail", person="Mango"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 2, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_log_finder=lambda cfg, tdate: None,
    )

    assert exit_code == 0
    assert [method for method, _ in calls] == ["sendMessage", "sendMessage", "sendMessage"]
    assert calls[2][1]["text"] == "Day 2: <tg-spoiler>Ardbeg Uigeadail, by Mango</tg-spoiler>"


def test_run_continues_posting_today_if_unspoiler_edit_fails() -> None:
    from teledram.cloudlog import PreviousLogRecord

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        calls.append(method)
        if method == "editMessageText":
            return httpx.Response(
                400,
                json={"ok": False, "description": "Bad Request: message to edit not found"},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 301}})

    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token="123:token",
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
    )
    entries = {
        1: DayEntry(day=1, show=True, selection="Talisker 10", person="Zoë"),
        2: DayEntry(day=2, show=True, selection="Ardbeg Uigeadail", person="Mango"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 2, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=1, target_date=date(2026, 12, 1), message_id=150
        ),
    )

    assert exit_code == 0
    assert calls == ["sendMessage", "sendMessage", "editMessageText", "sendMessage"]


def test_run_dry_run_previews_previous_day_unspoiler(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from teledram.cloudlog import PreviousLogRecord

    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token=None,
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
        test_date=date(2026, 12, 2),
        dry_run=True,
    )
    entries = {
        1: DayEntry(day=1, show=True, selection="Talisker 10", person="Zoë"),
        2: DayEntry(day=2, show=True, selection="Ardbeg Uigeadail", person="Mango"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 2, 15, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=1, target_date=date(2026, 12, 1), message_id=150
        ),
    )

    assert exit_code == 0
    logged = json.loads(capsys.readouterr().out.strip())
    assert logged["previous_log_day"] == 1
    assert logged["previous_log_message_id"] == 150
    assert logged["previous_log_unspoilered_text"] == "Day 1: Talisker 10, by Zoë"


def test_run_posts_tasting_notes_as_second_message_in_non_log_channel() -> None:
    sent: list[dict[str, object]] = []
    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token="123:token",
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
    )
    entries = {
        1: DayEntry(
            day=1,
            show=True,
            selection="Talisker 10",
            person="Zoë",
            tasting_notes="Colour: Gold.\nNose: Sea salt & peat.",
        ),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 1, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: _make_mock_telegram(sent),
    )

    assert exit_code == 0
    assert len(sent) == 4
    # 1. Reveal in main topic
    assert sent[0]["message_thread_id"] == 100
    assert sent[0]["parse_mode"] == "HTML"
    assert sent[0]["text"] == "Selection for day 1: <tg-spoiler>Talisker 10, by Zoë</tg-spoiler>!"
    # 2. Tasting notes in main topic (not log topic)
    assert sent[1]["message_thread_id"] == 100
    assert sent[1]["parse_mode"] == "HTML"
    assert sent[1]["text"] == (
        "Tasting notes:\n<tg-spoiler>Colour: Gold.\nNose: Sea salt &amp; peat.</tg-spoiler>"
    )
    # 3. Fact in main topic
    assert sent[2]["message_thread_id"] == 100
    assert "parse_mode" not in sent[2]
    assert sent[2]["text"] == select_fact(2026, 1).text
    # 4. Compact log in log topic (no tasting notes)
    assert sent[3]["message_thread_id"] == 300
    assert sent[3]["text"] == "Day 1: <tg-spoiler>Talisker 10, by Zoë</tg-spoiler>"
