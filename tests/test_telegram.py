"""Tests for teledram.telegram."""

from __future__ import annotations

import json

import httpx
import pytest

from teledram.telegram import (
    CHRISTMAS_FAREWELL_MESSAGE,
    TelegramAPIError,
    TelegramClient,
    format_fact_message,
    format_log_message,
    format_selection_message,
    format_tasting_notes_message,
    format_unspoilered_log_message,
    format_unspoilered_selection_message,
    format_unspoilered_tasting_notes_message,
)


def test_format_selection_message_escapes_html_preserves_markdown_chars() -> None:
    msg = format_selection_message(
        5,
        "Maker's Mark 12-Year-Old (55.4%) & <Reserve>!",
        "Zoë",
    )
    assert msg == (
        "Selection for day 5: "
        "<tg-spoiler>Maker's Mark 12-Year-Old (55.4%) &amp; &lt;Reserve&gt;!, by Zoë</tg-spoiler>!"
    )


def test_format_tasting_notes_message_wraps_multiline_spoiler_and_escapes_html() -> None:
    msg = format_tasting_notes_message("Colour: Gold & amber.\r\nNose: Smoke <peat> & oak.")
    assert msg == (
        "Tasting notes:\n"
        "<tg-spoiler>Colour: Gold &amp; amber.\nNose: Smoke &lt;peat&gt; &amp; oak.</tg-spoiler>"
    )


def test_format_log_message_uses_day_prefix_and_escapes_html() -> None:
    msg = format_log_message(
        1,
        "Maker's Mark 12-Year-Old (55.4%) & <Reserve>",
        "Zoë",
    )
    assert msg == (
        "Day 1: "
        "<tg-spoiler>Maker's Mark 12-Year-Old (55.4%) &amp; &lt;Reserve&gt;, by Zoë</tg-spoiler>"
    )


def test_send_message_posts_expected_payload() -> None:
    requests_seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/bot999:secret-token/sendMessage"
        requests_seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with TelegramClient("999:secret-token", http_client=http_client) as tg:
        msg_id = tg.send_message(
            "-100123",
            "Selection for day 1: <tg-spoiler>Ardbeg 10, by Zoë</tg-spoiler>!",
            parse_mode="HTML",
        )

    assert msg_id == 42
    assert requests_seen == [
        {
            "chat_id": "-100123",
            "text": "Selection for day 1: <tg-spoiler>Ardbeg 10, by Zoë</tg-spoiler>!",
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
    ]


def test_send_message_redacts_token_on_error() -> None:
    secret = "123456:VERY_SECRET_BOT_TOKEN"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"Failed connecting to https://api.telegram.org/bot{secret}/sendMessage "
            f"(encoded: 123456%3AVERY_SECRET_BOT_TOKEN)"
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with TelegramClient(secret, http_client=http_client, max_attempts=1) as tg:
        with pytest.raises(TelegramAPIError) as exc_info:
            tg.send_message("-100123", "hello")

    assert secret not in str(exc_info.value)
    assert "123456%3AVERY_SECRET_BOT_TOKEN" not in str(exc_info.value)
    assert "<REDACTED>" in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_send_message_redacts_token_on_non_transport_http_error() -> None:
    secret = "123456:ANOTHER_SECRET_TOKEN"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects(f"Redirect loop on https://api.telegram.org/bot{secret}/sendMessage")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with TelegramClient(secret, http_client=http_client, max_attempts=1) as tg:
        with pytest.raises(TelegramAPIError) as exc_info:
            tg.send_message("-100123", "hello")

    assert secret not in str(exc_info.value)
    assert "<REDACTED>" in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_telegram_client_repr_hides_token() -> None:
    secret = "123456:SECRET_REPR_TOKEN"
    http_client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    with TelegramClient(secret, http_client=http_client) as tg:
        assert secret not in repr(tg)


def test_send_message_includes_thread_id_when_set() -> None:
    requests_seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 77}})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with TelegramClient("999:secret-token", http_client=http_client) as tg:
        msg_id = tg.send_message(
            "-100123",
            "Hello topic!",
            message_thread_id=456,
        )

    assert msg_id == 77
    assert requests_seen == [
        {
            "chat_id": "-100123",
            "text": "Hello topic!",
            "message_thread_id": 456,
            "link_preview_options": {"is_disabled": True},
        }
    ]


def test_format_unspoilered_log_message() -> None:
    msg = format_unspoilered_log_message(1, "Maker's Mark & <Reserve>", "Zoë")
    assert msg == "Day 1: Maker's Mark & <Reserve>, by Zoë"


def test_format_unspoilered_selection_message() -> None:
    msg = format_unspoilered_selection_message(2, "Maker's Mark & <Reserve>", "Zoë")
    assert msg == "Selection for day 2: Maker's Mark & <Reserve>, by Zoë!"


def test_format_unspoilered_tasting_notes_message() -> None:
    msg = format_unspoilered_tasting_notes_message("Colour: Gold & amber.\r\nNose: Smoke <peat>.")
    assert msg == "Tasting notes:\nColour: Gold & amber.\nNose: Smoke <peat>."


def test_format_fact_message() -> None:
    msg = format_fact_message("  The Scottish Parliament first taxed whisky in 1644.  ")
    assert msg == "Fun fact: The Scottish Parliament first taxed whisky in 1644."


def test_christmas_farewell_message_text() -> None:
    assert CHRISTMAS_FAREWELL_MESSAGE == (
        "Merry Christmas, friends! We've ta'en a cup o' kindness yet — twenty-four of them, "
        "in fact. The last spoilers are lifted and the advent calendar is complete. "
        "Here's to guid company, fine whisky, and auld lang syne — see you next December!"
    )


def test_edit_message_text_posts_expected_payload() -> None:
    requests_seen: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with TelegramClient("999:secret-token", http_client=http_client) as tg:
        edited = tg.edit_message_text("-100123", 42, "Day 1: Ardbeg 10, by Zoë")

    assert edited is True
    assert requests_seen == [
        (
            "/bot999:secret-token/editMessageText",
            {
                "chat_id": "-100123",
                "message_id": 42,
                "text": "Day 1: Ardbeg 10, by Zoë",
                "link_preview_options": {"is_disabled": True},
            },
        )
    ]


def test_edit_message_text_returns_false_when_not_modified() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": (
                    "Bad Request: message is not modified: "
                    "specified new message content is exactly the same"
                ),
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with TelegramClient("999:secret-token", http_client=http_client) as tg:
        edited = tg.edit_message_text("-100123", 42, "Day 1: Ardbeg 10, by Zoë")

    assert edited is False


def test_edit_message_text_raises_on_other_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message to edit not found",
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with TelegramClient("999:secret-token", http_client=http_client) as tg:
        with pytest.raises(TelegramAPIError, match="message to edit not found"):
            tg.edit_message_text("-100123", 42, "Day 1: Ardbeg 10, by Zoë")
