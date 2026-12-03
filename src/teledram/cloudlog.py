"""Google Cloud Logging lookups for finding TeleDram's previous spoilered message IDs."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date

import google.auth
import httpx
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request

LOGGING_READ_SCOPE = "https://www.googleapis.com/auth/logging.read"
LOGGING_API_URL = "https://logging.googleapis.com/v2/entries:list"
POSTED_LOG_EVENT_MESSAGE = "Posted whisky log message."
POSTED_SELECTION_EVENT_MESSAGE = "Posted whisky selection message."
POSTED_TASTING_NOTES_EVENT_MESSAGE = "Posted whisky tasting notes message."

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9:._-]+$")
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


class CloudLogError(RuntimeError):
    """Raised when querying Google Cloud Logging fails."""


@dataclass(frozen=True, slots=True)
class PreviousLogRecord:
    day: int
    target_date: date
    message_id: int


@dataclass(frozen=True, slots=True)
class PreviousMainMessagesRecord:
    day: int
    target_date: date
    selection_message_id: int | None
    tasting_notes_message_id: int | None = None


def _redact_token(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "<REDACTED>")


def _escape_filter_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _parse_int_field(raw: object) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float) and raw.is_integer():
        return int(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if text.isdigit():
            return int(text)
    return None


def _get_logging_credentials() -> tuple[str, str | None]:
    try:
        credentials, detected_project = google.auth.default(scopes=[LOGGING_READ_SCOPE])
        credentials.refresh(Request())
    except GoogleAuthError as exc:
        raise CloudLogError(f"Google Cloud Logging authentication failed: {exc}") from None
    if not credentials.token:
        raise CloudLogError("Google ADC did not return an OAuth2 access token for Cloud Logging.")
    return str(credentials.token), detected_project


def _extract_previous_log_record(
    entries: list[dict[str, object]],
    *,
    target_date: date,
    log_thread_id: int | None,
    exact_date: bool = False,
) -> PreviousLogRecord | None:
    """Return the most recent matching December log entry (earlier day or exact day)."""
    for entry in entries:
        payload = entry.get("jsonPayload")
        if not isinstance(payload, dict):
            continue

        raw_thread = payload.get("log_thread_id")
        entry_thread = _parse_int_field(raw_thread)
        if entry_thread != log_thread_id:
            continue

        raw_msg_id = payload.get("log_message_id")
        msg_id = _parse_int_field(raw_msg_id)
        if msg_id is None or msg_id <= 0:
            continue

        raw_date = payload.get("target_date")
        if not isinstance(raw_date, str):
            continue
        match = _ISO_DATE_RE.fullmatch(raw_date.strip())
        if not match:
            continue

        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if year != target_date.year or month != 12:
            continue
        if exact_date:
            if day != target_date.day:
                continue
        elif not (1 <= day < target_date.day):
            continue

        return PreviousLogRecord(
            day=day,
            target_date=date(year, month, day),
            message_id=msg_id,
        )

    return None


def _extract_previous_main_messages_record(
    entries: list[dict[str, object]],
    *,
    target_date: date,
    thread_id: int | None,
    exact_date: bool = False,
) -> PreviousMainMessagesRecord | None:
    """Return the most recent matching December day's main-topic spoilered message IDs."""
    chosen_date: date | None = None
    selection_msg_id: int | None = None
    tasting_notes_msg_id: int | None = None

    for entry in entries:
        payload = entry.get("jsonPayload")
        if not isinstance(payload, dict):
            continue

        msg_type = payload.get("message")
        if msg_type not in {POSTED_SELECTION_EVENT_MESSAGE, POSTED_TASTING_NOTES_EVENT_MESSAGE}:
            continue

        entry_thread = _parse_int_field(payload.get("thread_id"))
        if entry_thread != thread_id:
            continue

        raw_date = payload.get("target_date")
        if not isinstance(raw_date, str):
            continue
        match = _ISO_DATE_RE.fullmatch(raw_date.strip())
        if not match:
            continue

        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if year != target_date.year or month != 12:
            continue
        if exact_date:
            if day != target_date.day:
                continue
        elif not (1 <= day < target_date.day):
            continue
        entry_date = date(year, month, day)

        if msg_type == POSTED_SELECTION_EVENT_MESSAGE:
            msg_id = _parse_int_field(payload.get("message_1_id"))
            if msg_id is None or msg_id <= 0:
                continue
            if chosen_date is None:
                chosen_date = entry_date
            elif entry_date != chosen_date:
                continue
            if selection_msg_id is None:
                selection_msg_id = msg_id
        else:
            tn_id = _parse_int_field(payload.get("tasting_notes_message_id"))
            if tn_id is None or tn_id <= 0:
                continue
            parent_sel_id = _parse_int_field(payload.get("message_1_id"))
            if parent_sel_id is not None and parent_sel_id <= 0:
                parent_sel_id = None
            if chosen_date is None:
                chosen_date = entry_date
            elif entry_date != chosen_date:
                continue
            if (
                selection_msg_id is not None
                and parent_sel_id is not None
                and parent_sel_id != selection_msg_id
            ):
                continue
            if tasting_notes_msg_id is None:
                tasting_notes_msg_id = tn_id
            if selection_msg_id is None and parent_sel_id is not None:
                selection_msg_id = parent_sel_id

        if selection_msg_id is not None and tasting_notes_msg_id is not None:
            break

    if chosen_date is None:
        return None

    return PreviousMainMessagesRecord(
        day=chosen_date.day,
        target_date=chosen_date,
        selection_message_id=selection_msg_id,
        tasting_notes_message_id=tasting_notes_msg_id,
    )


def _query_cloud_log_entries(
    *,
    project_id: str | None,
    filter_expr: str,
    http_client: httpx.Client | None = None,
    access_token: str | None = None,
    max_attempts: int = 3,
) -> list[dict[str, object]]:
    """Execute a Cloud Logging entries:list query and return raw log entry dicts."""
    detected_project: str | None = None
    if access_token is not None:
        token = access_token
    else:
        token, detected_project = _get_logging_credentials()

    resolved_project = (project_id or detected_project or "").strip()
    if not resolved_project:
        return []
    if not _PROJECT_ID_RE.fullmatch(resolved_project):
        raise CloudLogError(f"Invalid GCP project ID {resolved_project!r}.")

    request_body = {
        "resourceNames": [f"projects/{resolved_project}"],
        "filter": filter_expr,
        "orderBy": "timestamp desc",
        "pageSize": 100,
    }
    headers = {"Authorization": f"Bearer {token}"}

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0)

    try:
        for attempt in range(1, max_attempts + 1):
            try:
                response = client.post(LOGGING_API_URL, headers=headers, json=request_body)
            except httpx.TransportError as exc:
                if attempt < max_attempts:
                    time.sleep(0.5 * attempt)
                    continue
                raise CloudLogError(
                    f"Network error calling Cloud Logging API after {max_attempts} attempts: "
                    f"{_redact_token(str(exc), token)}"
                ) from None
            except httpx.HTTPError as exc:
                raise CloudLogError(
                    f"HTTP error calling Cloud Logging API: {_redact_token(str(exc), token)}"
                ) from None

            if response.status_code in {429, 500, 502, 503, 504} and attempt < max_attempts:
                time.sleep(0.5 * attempt)
                continue

            if response.status_code == 403:
                raise CloudLogError(
                    "Permission denied reading Cloud Logging entries. "
                    "Ensure teledram-runner has roles/logging.viewer on the GCP project."
                )
            if response.status_code >= 400:
                raise CloudLogError(
                    f"Cloud Logging API error (HTTP {response.status_code}): "
                    f"{_redact_token(response.text, token)}"
                )

            try:
                payload = response.json()
            except ValueError:
                raise CloudLogError(
                    f"Cloud Logging API returned non-JSON response (HTTP {response.status_code})."
                ) from None

            raw_entries = payload.get("entries", [])
            if not isinstance(raw_entries, list):
                return []
            return raw_entries

        raise CloudLogError("Cloud Logging entries:list exhausted retry attempts.")
    finally:
        if owns_client:
            client.close()


def _find_log_message(
    *,
    project_id: str | None,
    env: str,
    target_date: date,
    log_channel_id: str,
    log_thread_id: int | None,
    exact_date: bool,
    http_client: httpx.Client | None = None,
    access_token: str | None = None,
    max_attempts: int = 3,
) -> PreviousLogRecord | None:
    filter_parts = [
        'resource.type="cloud_run_job"',
        f'jsonPayload.message="{_escape_filter_value(POSTED_LOG_EVENT_MESSAGE)}"',
        f'jsonPayload.env="{_escape_filter_value(env)}"',
        f'jsonPayload.log_channel_id="{_escape_filter_value(log_channel_id)}"',
        f'timestamp>="{target_date.year:04d}-11-01T00:00:00Z"',
    ]
    if exact_date:
        filter_parts.append(f'jsonPayload.target_date="{target_date.isoformat()}"')
    if log_thread_id is not None:
        filter_parts.append(f"jsonPayload.log_thread_id={log_thread_id}")

    raw_entries = _query_cloud_log_entries(
        project_id=project_id,
        filter_expr=" AND ".join(filter_parts),
        http_client=http_client,
        access_token=access_token,
        max_attempts=max_attempts,
    )
    return _extract_previous_log_record(
        raw_entries,
        target_date=target_date,
        log_thread_id=log_thread_id,
        exact_date=exact_date,
    )


def find_previous_log_message(
    *,
    project_id: str | None,
    env: str,
    target_date: date,
    log_channel_id: str,
    log_thread_id: int | None,
    http_client: httpx.Client | None = None,
    access_token: str | None = None,
    max_attempts: int = 3,
) -> PreviousLogRecord | None:
    """Query Cloud Logging for the most recent earlier December log message ID."""
    if target_date.day <= 1:
        return None
    return _find_log_message(
        project_id=project_id,
        env=env,
        target_date=target_date,
        log_channel_id=log_channel_id,
        log_thread_id=log_thread_id,
        exact_date=False,
        http_client=http_client,
        access_token=access_token,
        max_attempts=max_attempts,
    )


def find_log_message_for_date(
    *,
    project_id: str | None,
    env: str,
    target_date: date,
    log_channel_id: str,
    log_thread_id: int | None,
    http_client: httpx.Client | None = None,
    access_token: str | None = None,
    max_attempts: int = 3,
) -> PreviousLogRecord | None:
    """Query Cloud Logging for the log message ID posted on an exact December date."""
    return _find_log_message(
        project_id=project_id,
        env=env,
        target_date=target_date,
        log_channel_id=log_channel_id,
        log_thread_id=log_thread_id,
        exact_date=True,
        http_client=http_client,
        access_token=access_token,
        max_attempts=max_attempts,
    )


def _find_main_messages(
    *,
    project_id: str | None,
    env: str,
    target_date: date,
    channel_id: str,
    thread_id: int | None,
    exact_date: bool,
    http_client: httpx.Client | None = None,
    access_token: str | None = None,
    max_attempts: int = 3,
) -> PreviousMainMessagesRecord | None:
    msg_filter = (
        f'(jsonPayload.message="{_escape_filter_value(POSTED_SELECTION_EVENT_MESSAGE)}" '
        f'OR jsonPayload.message="{_escape_filter_value(POSTED_TASTING_NOTES_EVENT_MESSAGE)}")'
    )
    filter_parts = [
        'resource.type="cloud_run_job"',
        msg_filter,
        f'jsonPayload.env="{_escape_filter_value(env)}"',
        f'jsonPayload.channel_id="{_escape_filter_value(channel_id)}"',
        f'timestamp>="{target_date.year:04d}-11-01T00:00:00Z"',
    ]
    if exact_date:
        filter_parts.append(f'jsonPayload.target_date="{target_date.isoformat()}"')
    if thread_id is not None:
        filter_parts.append(f"jsonPayload.thread_id={thread_id}")

    raw_entries = _query_cloud_log_entries(
        project_id=project_id,
        filter_expr=" AND ".join(filter_parts),
        http_client=http_client,
        access_token=access_token,
        max_attempts=max_attempts,
    )
    return _extract_previous_main_messages_record(
        raw_entries,
        target_date=target_date,
        thread_id=thread_id,
        exact_date=exact_date,
    )


def find_previous_main_messages(
    *,
    project_id: str | None,
    env: str,
    target_date: date,
    channel_id: str,
    thread_id: int | None,
    http_client: httpx.Client | None = None,
    access_token: str | None = None,
    max_attempts: int = 3,
) -> PreviousMainMessagesRecord | None:
    """Query Cloud Logging for the most recent earlier December day's main-topic message IDs."""
    if target_date.day <= 1:
        return None
    return _find_main_messages(
        project_id=project_id,
        env=env,
        target_date=target_date,
        channel_id=channel_id,
        thread_id=thread_id,
        exact_date=False,
        http_client=http_client,
        access_token=access_token,
        max_attempts=max_attempts,
    )


def find_main_messages_for_date(
    *,
    project_id: str | None,
    env: str,
    target_date: date,
    channel_id: str,
    thread_id: int | None,
    http_client: httpx.Client | None = None,
    access_token: str | None = None,
    max_attempts: int = 3,
) -> PreviousMainMessagesRecord | None:
    """Query Cloud Logging for main-topic message IDs posted on an exact December date."""
    return _find_main_messages(
        project_id=project_id,
        env=env,
        target_date=target_date,
        channel_id=channel_id,
        thread_id=thread_id,
        exact_date=True,
        http_client=http_client,
        access_token=access_token,
        max_attempts=max_attempts,
    )
