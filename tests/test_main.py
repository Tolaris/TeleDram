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
    assert sent[1]["text"] == f"Fun fact: {select_fact(2026, 1).text}"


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
        previous_main_finder=lambda cfg, tdate: None,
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
    assert sent[1]["text"] == f"Fun fact: {select_fact(2026, 12).text}"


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
    assert logged["message_2_fact"] == f"Fun fact: {select_fact(2026, 1).text}"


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
        remove_spoilers=True,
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
        previous_main_finder=lambda cfg, tdate: None,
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
        remove_spoilers=True,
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
        previous_main_finder=lambda cfg, tdate: None,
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
        remove_spoilers=True,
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
        previous_main_finder=lambda cfg, tdate: None,
    )

    assert exit_code == 0
    assert calls == ["sendMessage", "sendMessage", "editMessageText", "sendMessage"]


def test_run_dry_run_previews_previous_day_unspoiler(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from teledram.cloudlog import PreviousLogRecord, PreviousMainMessagesRecord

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
        remove_spoilers=True,
        dry_run=True,
    )
    entries = {
        1: DayEntry(
            day=1,
            show=True,
            selection="Talisker 10",
            person="Zoë",
            tasting_notes="Colour: Gold.\nNose: Peat.",
        ),
        2: DayEntry(day=2, show=True, selection="Ardbeg Uigeadail", person="Mango"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 2, 15, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=1, target_date=date(2026, 12, 1), message_id=150
        ),
        previous_main_finder=lambda cfg, tdate: PreviousMainMessagesRecord(
            day=1,
            target_date=date(2026, 12, 1),
            selection_message_id=110,
            tasting_notes_message_id=111,
        ),
    )

    assert exit_code == 0
    logged = json.loads(capsys.readouterr().out.strip())
    assert logged["previous_main_day"] == 1
    assert logged["previous_selection_message_id"] == 110
    assert (
        logged["previous_selection_unspoilered_text"]
        == "Selection for day 1: Talisker 10, by Zoë!"
    )
    assert logged["previous_tasting_notes_message_id"] == 111
    assert (
        logged["previous_tasting_notes_unspoilered_text"]
        == "Tasting notes:\nColour: Gold.\nNose: Peat."
    )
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
    assert sent[2]["text"] == f"Fun fact: {select_fact(2026, 1).text}"
    # 4. Compact log in log topic (no tasting notes)
    assert sent[3]["message_thread_id"] == 300
    assert sent[3]["text"] == "Day 1: <tg-spoiler>Talisker 10, by Zoë</tg-spoiler>"


def test_run_unspoilers_all_previous_day_messages_on_day_3() -> None:
    from teledram.cloudlog import PreviousLogRecord, PreviousMainMessagesRecord

    calls: list[tuple[str, dict[str, object]]] = []
    counter = {"id": 300}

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
        remove_spoilers=True,
    )
    entries = {
        2: DayEntry(
            day=2,
            show=True,
            selection="Lagavulin 16 & <Special>",
            person="Zoë",
            tasting_notes="Colour: Amber.\nNose: Peat & smoke.",
        ),
        3: DayEntry(
            day=3,
            show=True,
            selection="Springbank 15",
            person="Mango",
            tasting_notes="Colour: Copper.\nNose: Sherry.",
        ),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 3, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_main_finder=lambda cfg, tdate: PreviousMainMessagesRecord(
            day=2,
            target_date=date(2026, 12, 2),
            selection_message_id=201,
            tasting_notes_message_id=202,
        ),
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=2,
            target_date=date(2026, 12, 2),
            message_id=204,
        ),
    )

    assert exit_code == 0
    assert [method for method, _ in calls] == [
        "editMessageText",  # 0: unspoiler Day 2 selection
        "editMessageText",  # 1: unspoiler Day 2 tasting notes
        "sendMessage",  # 2: post Day 3 selection
        "sendMessage",  # 3: post Day 3 tasting notes
        "sendMessage",  # 4: post Day 3 fact
        "editMessageText",  # 5: unspoiler Day 2 log
        "sendMessage",  # 6: post Day 3 log
    ]
    assert calls[0][1] == {
        "chat_id": "-100prod",
        "message_id": 201,
        "text": "Selection for day 2: Lagavulin 16 & <Special>, by Zoë!",
        "link_preview_options": {"is_disabled": True},
    }
    assert calls[1][1] == {
        "chat_id": "-100prod",
        "message_id": 202,
        "text": "Tasting notes:\nColour: Amber.\nNose: Peat & smoke.",
        "link_preview_options": {"is_disabled": True},
    }
    assert calls[2][1]["text"] == (
        "Selection for day 3: <tg-spoiler>Springbank 15, by Mango</tg-spoiler>!"
    )
    assert calls[3][1]["text"] == (
        "Tasting notes:\n<tg-spoiler>Colour: Copper.\nNose: Sherry.</tg-spoiler>"
    )
    assert calls[4][1]["text"] == f"Fun fact: {select_fact(2026, 3).text}"
    assert calls[5][1] == {
        "chat_id": "-100prod",
        "message_id": 204,
        "text": "Day 2: Lagavulin 16 & <Special>, by Zoë",
        "link_preview_options": {"is_disabled": True},
    }
    assert calls[6][1]["text"] == "Day 3: <tg-spoiler>Springbank 15, by Mango</tg-spoiler>"


def test_run_continues_unspoilering_tasting_notes_and_posting_if_selection_edit_fails() -> None:
    from teledram.cloudlog import PreviousMainMessagesRecord

    calls: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8"))
        calls.append((method, payload))
        if method == "editMessageText" and payload.get("message_id") == 201:
            return httpx.Response(
                400,
                json={"ok": False, "description": "Bad Request: message to edit not found"},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 301}})

    config = Config(
        env="test",
        sheet_id="sheet-id",
        sheet_tab="Day Test",
        bot_token="123:token",
        channel_id="-100test",
        thread_id=200,
        remove_spoilers=True,
    )
    entries = {
        2: DayEntry(
            day=2,
            show=True,
            selection="Talisker 10",
            person="Zoë",
            tasting_notes="Colour: Gold.",
        ),
        3: DayEntry(day=3, show=True, selection="Ardbeg 10", person="Mango"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 3, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_main_finder=lambda cfg, tdate: PreviousMainMessagesRecord(
            day=2,
            target_date=date(2026, 12, 2),
            selection_message_id=201,
            tasting_notes_message_id=202,
        ),
    )

    assert exit_code == 0
    assert [method for method, _ in calls] == [
        "editMessageText",
        "editMessageText",
        "sendMessage",
        "sendMessage",
    ]
    assert calls[1][1]["message_id"] == 202
    assert calls[1][1]["text"] == "Tasting notes:\nColour: Gold."


def test_run_christmas_day_unspoilers_day_24_and_posts_farewell() -> None:
    from teledram.cloudlog import PreviousLogRecord, PreviousMainMessagesRecord

    calls: list[tuple[str, dict[str, object]]] = []
    counter = {"id": 2500}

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
        remove_spoilers=True,
    )
    # Note: no Day 25 row in sheet — only Day 24 is needed for un-spoilering
    entries = {
        24: DayEntry(
            day=24,
            show=True,
            selection="Octomore 15.1",
            person="Zoë",
            tasting_notes="Colour: Pale gold.\nFinish: Endless smoke.",
        ),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 25, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_main_finder=lambda cfg, tdate: PreviousMainMessagesRecord(
            day=24,
            target_date=date(2026, 12, 24),
            selection_message_id=2401,
            tasting_notes_message_id=2402,
        ),
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=24,
            target_date=date(2026, 12, 24),
            message_id=2404,
        ),
    )

    assert exit_code == 0
    assert [method for method, _ in calls] == [
        "editMessageText",  # Day 24 selection
        "editMessageText",  # Day 24 tasting notes
        "editMessageText",  # Day 24 log
        "sendMessage",  # Merry Christmas farewell
    ]
    assert calls[0][1] == {
        "chat_id": "-100prod",
        "message_id": 2401,
        "text": "Selection for day 24: Octomore 15.1, by Zoë!",
        "link_preview_options": {"is_disabled": True},
    }
    assert calls[1][1] == {
        "chat_id": "-100prod",
        "message_id": 2402,
        "text": "Tasting notes:\nColour: Pale gold.\nFinish: Endless smoke.",
        "link_preview_options": {"is_disabled": True},
    }
    assert calls[2][1] == {
        "chat_id": "-100prod",
        "message_id": 2404,
        "text": "Day 24: Octomore 15.1, by Zoë",
        "link_preview_options": {"is_disabled": True},
    }
    assert calls[3][1] == {
        "chat_id": "-100prod",
        "text": (
            "Merry Christmas, friends! We've ta'en a cup o' kindness yet — twenty-four of them, "
            "in fact. The last spoilers are lifted and the advent calendar is complete. "
            "Here's to guid company, fine whisky, and auld lang syne — see you next December!"
        ),
        "message_thread_id": 100,
        "link_preview_options": {"is_disabled": True},
    }


def test_run_christmas_day_dry_run_previews_unspoilers_and_farewell(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from teledram.cloudlog import PreviousLogRecord, PreviousMainMessagesRecord

    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token=None,
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
        test_date=date(2026, 12, 25),
        remove_spoilers=True,
        dry_run=True,
    )
    entries = {
        24: DayEntry(
            day=24,
            show=True,
            selection="Octomore 15.1",
            person="Zoë",
            tasting_notes="Colour: Pale gold.",
        ),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 3, 12, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        previous_main_finder=lambda cfg, tdate: PreviousMainMessagesRecord(
            day=24,
            target_date=date(2026, 12, 24),
            selection_message_id=2401,
            tasting_notes_message_id=2402,
        ),
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=24,
            target_date=date(2026, 12, 24),
            message_id=2404,
        ),
    )

    assert exit_code == 0
    logged = json.loads(capsys.readouterr().out.strip())
    assert logged["dry_run"] is True
    assert logged["target_date"] == "2026-12-25"
    assert logged["christmas_message"] == (
        "Merry Christmas, friends! We've ta'en a cup o' kindness yet — twenty-four of them, "
        "in fact. The last spoilers are lifted and the advent calendar is complete. "
        "Here's to guid company, fine whisky, and auld lang syne — see you next December!"
    )
    assert logged["previous_main_day"] == 24
    assert logged["previous_selection_message_id"] == 2401
    assert logged["previous_tasting_notes_message_id"] == 2402
    assert logged["previous_log_day"] == 24
    assert logged["previous_log_message_id"] == 2404


def test_run_skips_december_26_without_test_date() -> None:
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
        now=datetime(2026, 12, 26, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=fake_fetch,
        telegram_client_factory=lambda _: _make_mock_telegram(sent),
    )

    assert exit_code == 0
    assert sheet_called is False
    assert sent == []


def test_run_unspoiler_day_1_edits_without_sending_new_messages() -> None:
    from teledram.cloudlog import PreviousLogRecord, PreviousMainMessagesRecord

    calls: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        payload = json.loads(request.content.decode("utf-8"))
        calls.append((method, payload))
        if method == "editMessageText" and payload.get("message_id") == 105:
            return httpx.Response(
                400,
                json={"ok": False, "description": "Bad Request: message is not modified"},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 101}})

    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token="123:token",
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
        unspoiler_day=date(2026, 12, 1),
    )
    entries = {
        1: DayEntry(
            day=1,
            show=True,
            selection="Talisker 10",
            person="Zoë",
            tasting_notes="Colour: Gold.\nNose: Peat.",
        ),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 28, 12, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_main_finder=lambda cfg, tdate: PreviousMainMessagesRecord(
            day=1,
            target_date=date(2026, 12, 1),
            selection_message_id=101,
            tasting_notes_message_id=102,
        ),
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=1,
            target_date=date(2026, 12, 1),
            message_id=105,
        ),
    )

    assert exit_code == 0
    assert [method for method, _ in calls] == [
        "editMessageText",
        "editMessageText",
        "editMessageText",
    ]
    assert calls[0][1]["message_id"] == 101
    assert calls[0][1]["text"] == "Selection for day 1: Talisker 10, by Zoë!"
    assert calls[1][1]["message_id"] == 102
    assert calls[1][1]["text"] == "Tasting notes:\nColour: Gold.\nNose: Peat."
    assert calls[2][1]["message_id"] == 105
    assert calls[2][1]["text"] == "Day 1: Talisker 10, by Zoë"


def test_run_unspoiler_day_dry_run_previews_edits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from teledram.cloudlog import PreviousLogRecord, PreviousMainMessagesRecord
    from teledram.main import build_parser

    parsed = build_parser().parse_args(["--unspoiler-day", "1", "--dry-run"])
    assert parsed.unspoiler_day == "1"
    assert parsed.dry_run is True

    config = Config(
        env="prod",
        sheet_id="sheet-id",
        sheet_tab="Day",
        bot_token=None,
        channel_id="-100prod",
        thread_id=100,
        log_channel_id="-100prod",
        log_thread_id=300,
        unspoiler_day=date(2026, 12, 1),
        dry_run=True,
    )
    entries = {
        1: DayEntry(day=1, show=True, selection="Talisker 10", person="Zoë"),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 3, 12, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        previous_main_finder=lambda cfg, tdate: PreviousMainMessagesRecord(
            day=1,
            target_date=date(2026, 12, 1),
            selection_message_id=101,
        ),
        previous_log_finder=lambda cfg, tdate: PreviousLogRecord(
            day=1,
            target_date=date(2026, 12, 1),
            message_id=105,
        ),
    )

    assert exit_code == 0
    logged = json.loads(capsys.readouterr().out.strip())
    assert logged["dry_run"] is True
    assert logged["unspoiler_day"] == "2026-12-01"
    assert logged["previous_main_day"] == 1
    assert logged["previous_selection_message_id"] == 101
    assert (
        logged["previous_selection_unspoilered_text"]
        == "Selection for day 1: Talisker 10, by Zoë!"
    )
    assert logged["previous_log_day"] == 1
    assert logged["previous_log_message_id"] == 105


def test_run_leaves_previous_spoilers_when_remove_spoilers_is_false() -> None:
    from teledram.main import build_parser

    assert build_parser().parse_args([]).remove_spoilers is None
    assert build_parser().parse_args(["--remove-spoilers"]).remove_spoilers is True
    assert build_parser().parse_args(["--no-remove-spoilers"]).remove_spoilers is False

    calls: list[tuple[str, dict[str, object]]] = []
    finder_called = False
    counter = {"id": 300}

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        calls.append((method, json.loads(request.content.decode("utf-8"))))
        counter["id"] += 1
        return httpx.Response(200, json={"ok": True, "result": {"message_id": counter["id"]}})

    def fail_if_called(cfg: Config, tdate: date) -> None:
        nonlocal finder_called
        finder_called = True
        return None

    # remove_spoilers defaults to False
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
    assert config.remove_spoilers is False

    entries = {
        2: DayEntry(day=2, show=True, selection="Lagavulin 16", person="Zoë"),
        3: DayEntry(
            day=3,
            show=True,
            selection="Springbank 15",
            person="Mango",
            tasting_notes="Colour: Copper.",
        ),
    }

    exit_code = run(
        config,
        now=datetime(2026, 12, 3, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=lambda sid, tab: entries,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_main_finder=fail_if_called,
        previous_log_finder=fail_if_called,
    )

    assert exit_code == 0
    assert finder_called is False
    assert [method for method, _ in calls] == [
        "sendMessage",  # Day 3 reveal
        "sendMessage",  # Day 3 tasting notes
        "sendMessage",  # Day 3 fact
        "sendMessage",  # Day 3 log
    ]


def test_run_christmas_day_leaves_day_24_spoilers_when_remove_spoilers_is_false() -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    sheet_called = False
    finder_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        calls.append((method, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 2501}})

    def fake_fetch(sid: str, tab: str) -> dict[int, DayEntry]:
        nonlocal sheet_called
        sheet_called = True
        return {}

    def fail_if_called(cfg: Config, tdate: date) -> None:
        nonlocal finder_called
        finder_called = True
        return None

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
    assert config.remove_spoilers is False

    exit_code = run(
        config,
        now=datetime(2026, 12, 25, 21, 0, tzinfo=LONDON_TZ),
        sheet_fetcher=fake_fetch,
        telegram_client_factory=lambda _: TelegramClient(
            "123:token", http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
        previous_main_finder=fail_if_called,
        previous_log_finder=fail_if_called,
    )

    from teledram.telegram import CHRISTMAS_FAREWELL_MESSAGE

    assert exit_code == 0
    assert sheet_called is False
    assert finder_called is False
    assert [method for method, _ in calls] == ["sendMessage"]
    assert calls[0][1]["text"] == CHRISTMAS_FAREWELL_MESSAGE
