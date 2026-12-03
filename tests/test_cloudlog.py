"""Tests for teledram.cloudlog."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from teledram.cloudlog import (
    CloudLogError,
    PreviousLogRecord,
    PreviousMainMessagesRecord,
    find_previous_log_message,
    find_previous_main_messages,
)


def test_find_previous_log_message_returns_none_on_day_1() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"entries": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = find_previous_log_message(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 1),
        log_channel_id="-100prod",
        log_thread_id=300,
        http_client=client,
        access_token="tok",
    )

    assert result is None
    assert called is False


def test_find_previous_log_message_picks_latest_earlier_matching_day() -> None:
    seen_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/entries:list"
        assert request.headers["Authorization"] == "Bearer test-token"
        seen_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "entries": [
                    # Same day (re-run): must be ignored
                    {
                        "jsonPayload": {
                            "target_date": "2026-12-04",
                            "log_thread_id": 300,
                            "log_message_id": 504,
                        }
                    },
                    # Different thread: must be ignored
                    {
                        "jsonPayload": {
                            "target_date": "2026-12-03",
                            "log_thread_id": 999,
                            "log_message_id": 503,
                        }
                    },
                    # Earlier day (day 2, e.g. day 3 was skipped), float JSON number
                    {
                        "jsonPayload": {
                            "target_date": "2026-12-02",
                            "log_thread_id": 300.0,
                            "log_message_id": 502.0,
                        }
                    },
                    # Older day 1
                    {
                        "jsonPayload": {
                            "target_date": "2026-12-01",
                            "log_thread_id": 300,
                            "log_message_id": 501,
                        }
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = find_previous_log_message(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 4),
        log_channel_id="-100prod",
        log_thread_id=300,
        http_client=client,
        access_token="test-token",
    )

    assert seen_body["resourceNames"] == ["projects/my-project"]
    assert seen_body["orderBy"] == "timestamp desc"
    assert 'jsonPayload.env="prod"' in str(seen_body["filter"])
    assert 'jsonPayload.log_channel_id="-100prod"' in str(seen_body["filter"])
    assert "jsonPayload.log_thread_id=300" in str(seen_body["filter"])
    assert result == PreviousLogRecord(
        day=2,
        target_date=date(2026, 12, 2),
        message_id=502,
    )


def test_find_previous_log_message_returns_none_when_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = find_previous_log_message(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 2),
        log_channel_id="-100prod",
        log_thread_id=None,
        http_client=client,
        access_token="tok",
    )

    assert result is None


def test_find_previous_log_message_handles_403_and_redacts_token() -> None:
    secret_token = "ya29.SUPER_SECRET_LOGGING_TOKEN"

    def handler_403(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="permission denied")

    client_403 = httpx.Client(transport=httpx.MockTransport(handler_403))
    with pytest.raises(CloudLogError, match="roles/logging.viewer"):
        find_previous_log_message(
            project_id="my-project",
            env="prod",
            target_date=date(2026, 12, 2),
            log_channel_id="-100prod",
            log_thread_id=300,
            http_client=client_403,
            access_token=secret_token,
            max_attempts=1,
        )

    def handler_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"error with token {secret_token}")

    client_500 = httpx.Client(transport=httpx.MockTransport(handler_500))
    with pytest.raises(CloudLogError) as exc_info:
        find_previous_log_message(
            project_id="my-project",
            env="prod",
            target_date=date(2026, 12, 2),
            log_channel_id="-100prod",
            log_thread_id=300,
            http_client=client_500,
            access_token=secret_token,
            max_attempts=1,
        )

    assert secret_token not in str(exc_info.value)
    assert "<REDACTED>" in str(exc_info.value)


def test_find_previous_main_messages_returns_none_on_day_1() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"entries": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = find_previous_main_messages(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 1),
        channel_id="-100prod",
        thread_id=100,
        http_client=client,
        access_token="tok",
    )

    assert result is None
    assert called is False


def test_find_previous_main_messages_returns_selection_and_tasting_notes() -> None:
    seen_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "entries": [
                    # Same day: must be ignored
                    {
                        "jsonPayload": {
                            "message": "Posted whisky selection message.",
                            "target_date": "2026-12-03",
                            "thread_id": 100,
                            "message_1_id": 301,
                        }
                    },
                    # Different thread: must be ignored
                    {
                        "jsonPayload": {
                            "message": "Posted whisky tasting notes message.",
                            "target_date": "2026-12-02",
                            "thread_id": 311,
                            "message_1_id": 901,
                            "tasting_notes_message_id": 902,
                        }
                    },
                    # Previous day tasting notes (posted right after selection)
                    {
                        "jsonPayload": {
                            "message": "Posted whisky tasting notes message.",
                            "target_date": "2026-12-02",
                            "thread_id": 100.0,
                            "message_1_id": 201.0,
                            "tasting_notes_message_id": 202.0,
                        }
                    },
                    # Previous day selection
                    {
                        "jsonPayload": {
                            "message": "Posted whisky selection message.",
                            "target_date": "2026-12-02",
                            "thread_id": 100,
                            "message_1_id": 201,
                        }
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = find_previous_main_messages(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 3),
        channel_id="-100prod",
        thread_id=100,
        http_client=client,
        access_token="tok",
    )

    assert 'jsonPayload.env="prod"' in str(seen_body["filter"])
    assert 'jsonPayload.channel_id="-100prod"' in str(seen_body["filter"])
    assert "jsonPayload.thread_id=100" in str(seen_body["filter"])
    assert "Posted whisky selection message." in str(seen_body["filter"])
    assert "Posted whisky tasting notes message." in str(seen_body["filter"])
    assert result == PreviousMainMessagesRecord(
        day=2,
        target_date=date(2026, 12, 2),
        selection_message_id=201,
        tasting_notes_message_id=202,
    )


def test_find_previous_main_messages_does_not_mix_older_days_or_older_runs() -> None:
    def handler_no_notes_on_latest_day(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "jsonPayload": {
                            "message": "Posted whisky selection message.",
                            "target_date": "2026-12-02",
                            "thread_id": 100,
                            "message_1_id": 210,
                        }
                    },
                    # Older run on day 2 with different message_1_id: must not be mixed in
                    {
                        "jsonPayload": {
                            "message": "Posted whisky tasting notes message.",
                            "target_date": "2026-12-02",
                            "thread_id": 100,
                            "message_1_id": 201,
                            "tasting_notes_message_id": 202,
                        }
                    },
                    # Older day 1 with tasting notes: must not be mixed in
                    {
                        "jsonPayload": {
                            "message": "Posted whisky tasting notes message.",
                            "target_date": "2026-12-01",
                            "thread_id": 100,
                            "message_1_id": 101,
                            "tasting_notes_message_id": 102,
                        }
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler_no_notes_on_latest_day))
    result = find_previous_main_messages(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 3),
        channel_id="-100prod",
        thread_id=100,
        http_client=client,
        access_token="tok",
    )

    assert result == PreviousMainMessagesRecord(
        day=2,
        target_date=date(2026, 12, 2),
        selection_message_id=210,
        tasting_notes_message_id=None,
    )


def test_find_previous_main_messages_finds_day_24_on_christmas() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "jsonPayload": {
                            "message": "Posted whisky tasting notes message.",
                            "target_date": "2026-12-24",
                            "thread_id": 100,
                            "message_1_id": 2401,
                            "tasting_notes_message_id": 2402,
                        }
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = find_previous_main_messages(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 25),
        channel_id="-100prod",
        thread_id=100,
        http_client=client,
        access_token="tok",
    )

    assert result == PreviousMainMessagesRecord(
        day=24,
        target_date=date(2026, 12, 24),
        selection_message_id=2401,
        tasting_notes_message_id=2402,
    )


def test_find_main_messages_for_date_finds_exact_day_1() -> None:
    from teledram.cloudlog import find_main_messages_for_date

    seen_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "jsonPayload": {
                            "message": "Posted whisky selection message.",
                            "target_date": "2026-12-02",
                            "thread_id": 137,
                            "message_1_id": 201,
                        }
                    },
                    {
                        "jsonPayload": {
                            "message": "Posted whisky selection message.",
                            "target_date": "2026-12-01",
                            "thread_id": 137,
                            "message_1_id": 101,
                        }
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = find_main_messages_for_date(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 1),
        channel_id="-100prod",
        thread_id=137,
        http_client=client,
        access_token="tok",
    )

    assert 'jsonPayload.target_date="2026-12-01"' in str(seen_body["filter"])
    assert result == PreviousMainMessagesRecord(
        day=1,
        target_date=date(2026, 12, 1),
        selection_message_id=101,
        tasting_notes_message_id=None,
    )


def test_find_log_message_for_date_finds_exact_day_1() -> None:
    from teledram.cloudlog import find_log_message_for_date

    seen_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_body.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "jsonPayload": {
                            "target_date": "2026-12-01",
                            "log_thread_id": 372,
                            "log_message_id": 105,
                        }
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = find_log_message_for_date(
        project_id="my-project",
        env="prod",
        target_date=date(2026, 12, 1),
        log_channel_id="-100prod",
        log_thread_id=372,
        http_client=client,
        access_token="tok",
    )

    assert 'jsonPayload.target_date="2026-12-01"' in str(seen_body["filter"])
    assert result == PreviousLogRecord(
        day=1,
        target_date=date(2026, 12, 1),
        message_id=105,
    )
