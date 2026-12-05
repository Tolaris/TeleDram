"""Configuration loading, environment switching, and date parsing for TeleDram."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

LONDON_TZ = ZoneInfo("Europe/London")

EnvMode = Literal["test", "prod"]

DEFAULT_TABS: dict[EnvMode, str] = {
    "test": "Day Test",
    "prod": "Day",
}

DEFAULT_FACT_SEED = "teledram-v1"

_TRUTHY = {"1", "true", "yes", "y", "on"}
_FALSY = {"", "0", "false", "no", "n", "off"}

_DEC_NAMES = r"(?:dec(?:ember)?)"
_DAY_ONLY_RE = re.compile(r"^(\d{1,2})$")
_DM_RE = re.compile(rf"^(\d{{1,2}})\s+{_DEC_NAMES}(?:[,\s]+(\d{{4}}))?$", re.IGNORECASE)
_MD_RE = re.compile(rf"^{_DEC_NAMES}\s+(\d{{1,2}})(?:[,\s]+(\d{{4}}))?$", re.IGNORECASE)
_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_SHEET_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class Config:
    env: EnvMode
    sheet_id: str
    sheet_tab: str
    bot_token: str | None = field(repr=False)
    channel_id: str | None
    thread_id: int | None = None
    log_channel_id: str | None = None
    log_thread_id: int | None = None
    gcp_project_id: str | None = None
    fact_seed: str = DEFAULT_FACT_SEED
    test_date: date | None = None
    unspoiler_day: date | None = None
    remove_spoilers: bool = False
    dry_run: bool = False
    all_days: bool = False


def parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUTHY:
        return True
    if normalized in _FALSY:
        return False
    raise ConfigError(f"Invalid boolean value: {raw!r}")


def parse_thread_id(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    try:
        value = int(text)
    except ValueError as exc:
        raise ConfigError(
            f"Telegram thread ID must be a positive integer, got {raw!r}"
        ) from exc
    if value <= 0:
        raise ConfigError(f"Telegram thread ID must be a positive integer, got {raw!r}")
    return value


def parse_env_mode(raw: str | None) -> EnvMode:
    value = (raw or "test").strip().lower()
    if value == "test":
        return "test"
    if value == "prod":
        return "prod"
    raise ConfigError(f"TELEDRAM_ENV must be 'test' or 'prod', got {raw!r}")


def _parse_december_date(
    raw: str,
    default_year: int,
    *,
    max_day: int,
    label: str,
) -> date:
    text = raw.strip()
    if not text:
        raise ConfigError(f"{label} cannot be empty.")

    year = default_year
    month = 12
    day: int

    if match := _DAY_ONLY_RE.match(text):
        day = int(match.group(1))
    elif match := _DM_RE.match(text):
        day = int(match.group(1))
        if match.group(2):
            year = int(match.group(2))
    elif match := _MD_RE.match(text):
        day = int(match.group(1))
        if match.group(2):
            year = int(match.group(2))
    elif match := _ISO_RE.match(text):
        year = int(match.group(1))
        month = int(match.group(2))
        day = int(match.group(3))
    else:
        raise ConfigError(
            f"Unsupported {label.lower()} format {raw!r}. "
            "Use formats like '12 Dec', 'Dec 12', '2026-12-12', or '12'."
        )

    if month != 12 or not (1 <= day <= max_day):
        raise ConfigError(
            f"{label} must be between December 1 and December {max_day}, got {raw!r} "
            f"(parsed as {year:04d}-{month:02d}-{day:02d})."
        )

    try:
        return date(year, month, day)
    except ValueError as exc:
        raise ConfigError(f"Invalid calendar date {raw!r}: {exc}") from exc


def parse_test_date(raw: str, default_year: int) -> date:
    """Parse a flexible December test date such as '12 Dec', 'Dec 12', '2026-12-12', or '12'."""
    return _parse_december_date(raw, default_year, max_day=25, label="Test date")


def parse_unspoiler_day(raw: str, default_year: int) -> date:
    """Parse a December day (1-24) to un-spoiler, such as '1', '1 Dec', or '2026-12-01'."""
    return _parse_december_date(raw, default_year, max_day=24, label="Unspoiler day")


def load_config(
    *,
    environ: Mapping[str, str] | None = None,
    env_override: str | None = None,
    sheet_id_override: str | None = None,
    sheet_tab_override: str | None = None,
    channel_id_override: str | None = None,
    thread_id_override: str | None = None,
    log_channel_id_override: str | None = None,
    log_thread_id_override: str | None = None,
    test_date_override: str | None = None,
    unspoiler_day_override: str | None = None,
    remove_spoilers_override: bool | None = None,
    fact_seed_override: str | None = None,
    dry_run_override: bool | None = None,
    all_days: bool = False,
    now: datetime | None = None,
) -> Config:
    """Build validated Config from CLI arguments and environment variables."""
    env_map = os.environ if environ is None else environ
    london_now = (now or datetime.now(tz=LONDON_TZ)).astimezone(LONDON_TZ)

    env_mode = parse_env_mode(
        env_override if env_override is not None else env_map.get("TELEDRAM_ENV")
    )

    sheet_id = (
        sheet_id_override
        if sheet_id_override is not None
        else env_map.get("GOOGLE_SHEET_ID", "")
    ).strip()
    if not sheet_id:
        raise ConfigError(
            "GOOGLE_SHEET_ID is required (pass --sheet-id or set GOOGLE_SHEET_ID)."
        )
    if not _SHEET_ID_RE.fullmatch(sheet_id):
        raise ConfigError(
            f"GOOGLE_SHEET_ID must contain only letters, digits, '-' and '_', got {sheet_id!r}."
        )

    raw_tab = (
        sheet_tab_override
        if sheet_tab_override is not None
        else env_map.get("GOOGLE_SHEET_TAB", "")
    ).strip()
    sheet_tab = raw_tab or DEFAULT_TABS[env_mode]

    dry_run = (
        dry_run_override
        if dry_run_override is not None
        else parse_bool(env_map.get("TELEDRAM_DRY_RUN"), default=False)
    )
    remove_spoilers = (
        remove_spoilers_override
        if remove_spoilers_override is not None
        else parse_bool(env_map.get("TELEDRAM_REMOVE_SPOILERS"), default=False)
    )
    if all_days and not dry_run:
        raise ConfigError("--all-days can only be used together with --dry-run.")

    raw_test_date = (
        test_date_override
        if test_date_override is not None
        else env_map.get("TELEDRAM_TEST_DATE", "")
    ).strip()
    test_date = (
        parse_test_date(raw_test_date, default_year=london_now.year)
        if raw_test_date
        else None
    )

    raw_unspoiler_day = (
        unspoiler_day_override
        if unspoiler_day_override is not None
        else env_map.get("TELEDRAM_UNSPOILER_DAY", "")
    ).strip()
    unspoiler_day = (
        parse_unspoiler_day(raw_unspoiler_day, default_year=london_now.year)
        if raw_unspoiler_day
        else None
    )
    if unspoiler_day is not None and all_days:
        raise ConfigError("--unspoiler-day cannot be combined with --all-days.")
    if unspoiler_day is not None and test_date is not None:
        raise ConfigError("--unspoiler-day cannot be combined with --test-date.")

    bot_token = env_map.get("TELEGRAM_BOT_TOKEN", "").strip() or None

    test_channel_env = env_map.get("TELEGRAM_TEST_CHANNEL_ID", "").strip()
    if channel_id_override is not None and channel_id_override.strip():
        channel_id: str | None = channel_id_override.strip()
    elif env_mode == "test":
        channel_id = (
            test_channel_env
            or env_map.get("TELEGRAM_CHANNEL_ID", "").strip()
            or None
        )
    else:
        channel_id = env_map.get("TELEGRAM_CHANNEL_ID", "").strip() or None

    if thread_id_override is not None and thread_id_override.strip():
        thread_id = parse_thread_id(thread_id_override)
    elif env_mode == "test":
        raw_test_thread = env_map.get("TELEGRAM_TEST_THREAD_ID", "").strip()
        if raw_test_thread:
            thread_id = parse_thread_id(raw_test_thread)
        elif not test_channel_env:
            thread_id = parse_thread_id(env_map.get("TELEGRAM_THREAD_ID"))
        else:
            thread_id = None
    else:
        thread_id = parse_thread_id(env_map.get("TELEGRAM_THREAD_ID"))

    raw_log_channel_override = (log_channel_id_override or "").strip()
    raw_log_thread_override = (log_thread_id_override or "").strip()

    if raw_log_channel_override or raw_log_thread_override:
        log_channel_id: str | None = raw_log_channel_override or channel_id
        log_thread_id = parse_thread_id(raw_log_thread_override)
    elif env_mode == "prod":
        raw_log_channel = env_map.get("TELEGRAM_LOG_CHANNEL_ID", "").strip()
        raw_log_thread = env_map.get("TELEGRAM_LOG_THREAD_ID", "").strip()
        if raw_log_channel or raw_log_thread:
            log_channel_id = raw_log_channel or channel_id
            log_thread_id = parse_thread_id(raw_log_thread)
        else:
            log_channel_id = None
            log_thread_id = None
    else:
        raw_test_log_channel = env_map.get("TELEGRAM_TEST_LOG_CHANNEL_ID", "").strip()
        raw_test_log_thread = env_map.get("TELEGRAM_TEST_LOG_THREAD_ID", "").strip()
        if raw_test_log_channel or raw_test_log_thread:
            log_channel_id = raw_test_log_channel or channel_id
            log_thread_id = parse_thread_id(raw_test_log_thread)
        else:
            log_channel_id = None
            log_thread_id = None

    if not dry_run:
        if not bot_token:
            raise ConfigError(
                "TELEGRAM_BOT_TOKEN is required unless running with --dry-run."
            )
        if not channel_id:
            raise ConfigError(
                "TELEGRAM_CHANNEL_ID (or TELEGRAM_TEST_CHANNEL_ID in test mode) "
                "is required unless running with --dry-run."
            )

    gcp_project_id = (
        env_map.get("GCP_PROJECT_ID", "").strip()
        or env_map.get("GOOGLE_CLOUD_PROJECT", "").strip()
        or env_map.get("PROJECT_ID", "").strip()
        or None
    )

    fact_seed = (
        fact_seed_override
        if fact_seed_override is not None
        else env_map.get("FACT_SEED", DEFAULT_FACT_SEED)
    ).strip() or DEFAULT_FACT_SEED

    return Config(
        env=env_mode,
        sheet_id=sheet_id,
        sheet_tab=sheet_tab,
        bot_token=bot_token,
        channel_id=channel_id,
        thread_id=thread_id,
        log_channel_id=log_channel_id,
        log_thread_id=log_thread_id,
        gcp_project_id=gcp_project_id,
        fact_seed=fact_seed,
        test_date=test_date,
        unspoiler_day=unspoiler_day,
        remove_spoilers=remove_spoilers,
        dry_run=dry_run,
        all_days=all_days,
    )
