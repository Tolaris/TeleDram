"""Telegram Bot API client and spoiler message formatting for TeleDram."""

from __future__ import annotations

import html
import time
from urllib.parse import quote

import httpx

TELEGRAM_API_BASE = "https://api.telegram.org"

CHRISTMAS_FAREWELL_MESSAGE = (
    "Merry Christmas, friends! We've ta'en a cup o' kindness yet — twenty-four of them, "
    "in fact. The last spoilers are lifted and the advent calendar is complete. "
    "Here's to guid company, fine whisky, and auld lang syne — see you next December!"
)


class TelegramAPIError(RuntimeError):
    """Raised when the Telegram Bot API rejects or fails a sendMessage request."""


def format_selection_message(day: int, selection: str, person: str) -> str:
    """Format the daily whisky reveal message using Telegram HTML spoiler tags.

    Uses `<tg-spoiler>` with `parse_mode="HTML"` so whisky names containing MarkdownV2
    special characters (e.g., hyphens, parentheses, decimals, exclamation marks) never
    break formatting while rendering identically to `||...||`.
    """
    clean_selection = html.escape(selection.strip(), quote=False)
    clean_person = html.escape(person.strip(), quote=False)
    return (
        f"Selection for day {day}: "
        f"<tg-spoiler>{clean_selection}, by {clean_person}</tg-spoiler>!"
    )


def format_unspoilered_selection_message(day: int, selection: str, person: str) -> str:
    """Format the un-spoilered daily whisky reveal message."""
    return f"Selection for day {day}: {selection.strip()}, by {person.strip()}!"


def format_tasting_notes_message(tasting_notes: str) -> str:
    """Format the tasting notes message with Telegram HTML spoiler tags."""
    normalized = tasting_notes.replace("\r\n", "\n").replace("\r", "\n").strip()
    clean_notes = html.escape(normalized, quote=False)
    return f"Tasting notes:\n<tg-spoiler>{clean_notes}</tg-spoiler>"


def format_unspoilered_tasting_notes_message(tasting_notes: str) -> str:
    """Format the un-spoilered tasting notes message."""
    normalized = tasting_notes.replace("\r\n", "\n").replace("\r", "\n").strip()
    return f"Tasting notes:\n{normalized}"


def format_log_message(day: int, selection: str, person: str) -> str:
    """Format the compact daily log message (`Day N: ||$SELECTION, by $PERSON||`)."""
    clean_selection = html.escape(selection.strip(), quote=False)
    clean_person = html.escape(person.strip(), quote=False)
    return f"Day {day}: <tg-spoiler>{clean_selection}, by {clean_person}</tg-spoiler>"


def format_unspoilered_log_message(day: int, selection: str, person: str) -> str:
    """Format the un-spoilered daily log message (`Day N: $SELECTION, by $PERSON`)."""
    return f"Day {day}: {selection.strip()}, by {person.strip()}"


def format_fact_message(fact_text: str) -> str:
    """Format the daily whisky fact message (`Fun fact: $FACT`)."""
    return f"Fun fact: {fact_text.strip()}"


class TelegramClient:
    """Minimal outbound-only client for the Telegram Bot HTTP API."""

    def __init__(
        self,
        bot_token: str,
        *,
        http_client: httpx.Client | None = None,
        api_base: str = TELEGRAM_API_BASE,
        max_attempts: int = 3,
    ) -> None:
        if not bot_token.strip():
            raise ValueError("bot_token must not be empty.")
        self._bot_token = bot_token.strip()
        self._api_base = api_base.rstrip("/")
        self._max_attempts = max_attempts
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=15.0)

    def __repr__(self) -> str:
        return f"TelegramClient(api_base={self._api_base!r})"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> TelegramClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _redact(self, text: str) -> str:
        redacted = text.replace(self._bot_token, "<REDACTED>")
        encoded = quote(self._bot_token, safe="")
        if encoded != self._bot_token:
            redacted = redacted.replace(encoded, "<REDACTED>")
        return redacted

    def _post_api(
        self,
        method: str,
        payload: dict[str, object],
    ) -> tuple[int, dict[str, object], str]:
        """POST a Telegram Bot API method with retries and token redaction."""
        url = f"{self._api_base}/bot{self._bot_token}/{method}"

        for attempt in range(1, self._max_attempts + 1):
            try:
                response = self._client.post(url, json=payload)
            except httpx.TransportError as exc:
                if attempt < self._max_attempts:
                    time.sleep(0.5 * attempt)
                    continue
                raise TelegramAPIError(
                    f"Network error calling Telegram {method} after {self._max_attempts} "
                    f"attempts: {self._redact(str(exc))}"
                ) from None
            except httpx.HTTPError as exc:
                raise TelegramAPIError(
                    f"HTTP error calling Telegram {method}: {self._redact(str(exc))}"
                ) from None

            if response.status_code == 429 and attempt < self._max_attempts:
                retry_after = 1.0
                try:
                    retry_after = float(
                        response.json().get("parameters", {}).get("retry_after", 1.0)
                    )
                except ValueError:
                    pass
                time.sleep(min(retry_after, 10.0))
                continue

            if response.status_code in {500, 502, 503, 504} and attempt < self._max_attempts:
                time.sleep(0.5 * attempt)
                continue

            try:
                body = response.json()
            except ValueError:
                raise TelegramAPIError(
                    f"Telegram API returned non-JSON response (HTTP {response.status_code})."
                ) from None

            if not isinstance(body, dict):
                raise TelegramAPIError(
                    f"Telegram API returned unexpected JSON body (HTTP {response.status_code})."
                )
            return response.status_code, body, response.text

        raise TelegramAPIError(f"Telegram {method} exhausted retry attempts.")

    def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        parse_mode: str | None = None,
        message_thread_id: int | None = None,
    ) -> int:
        """Send a single message to a Telegram channel/chat (or topic) and return its message_id."""
        payload: dict[str, object] = {
            "chat_id": chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id

        status_code, body, raw_text = self._post_api("sendMessage", payload)

        if status_code >= 400 or not body.get("ok"):
            description = body.get("description", raw_text)
            raise TelegramAPIError(
                f"Telegram API error (HTTP {status_code}): {self._redact(str(description))}"
            )

        result = body.get("result")
        message_id = result.get("message_id") if isinstance(result, dict) else None
        if not isinstance(message_id, int):
            raise TelegramAPIError("Telegram API response missing integer result.message_id.")
        return message_id

    def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
    ) -> bool:
        """Edit an existing bot message. Returns False if already unchanged, True if edited."""
        payload: dict[str, object] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode

        status_code, body, raw_text = self._post_api("editMessageText", payload)

        if status_code >= 400 or not body.get("ok"):
            description = str(body.get("description", raw_text))
            if "message is not modified" in description.lower():
                return False
            raise TelegramAPIError(
                f"Telegram API error (HTTP {status_code}): {self._redact(description)}"
            )

        return True
