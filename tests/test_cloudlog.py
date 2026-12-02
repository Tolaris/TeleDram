"""Tests for teledram.cloudlog."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from teledram.cloudlog import CloudLogError, PreviousLogRecord, find_previous_log_message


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
