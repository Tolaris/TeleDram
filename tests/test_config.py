"""Tests for teledram.config."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from teledram.config import LONDON_TZ, ConfigError, load_config, parse_test_date


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", date(2026, 12, 1)),
        ("12", date(2026, 12, 12)),
        ("24", date(2026, 12, 24)),
        ("25", date(2026, 12, 25)),
        ("25 Dec", date(2026, 12, 25)),
        ("2026-12-25", date(2026, 12, 25)),
        ("12 Dec", date(2026, 12, 12)),
        ("12 dec", date(2026, 12, 12)),
        ("12 December", date(2026, 12, 12)),
        ("Dec 12", date(2026, 12, 12)),
        ("December 12", date(2026, 12, 12)),
        ("12 Dec 2028", date(2028, 12, 12)),
        ("Dec 12, 2028", date(2028, 12, 12)),
        ("2026-12-12", date(2026, 12, 12)),
    ],
)
def test_parse_test_date_valid(raw: str, expected: date) -> None:
    assert parse_test_date(raw, default_year=2026) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "0",
        "26",
        "26 Dec",
        "2026-11-29",
        "2026-12-26",
        "12 Jan",
        "not-a-date",
    ],
)
def test_parse_test_date_invalid(raw: str) -> None:
    with pytest.raises(ConfigError):
        parse_test_date(raw, default_year=2026)


def test_load_config_requires_sheet_id() -> None:
    with pytest.raises(ConfigError, match="GOOGLE_SHEET_ID"):
        load_config(environ={"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHANNEL_ID": "-1001"})


def test_load_config_test_and_prod_switching() -> None:
    base_env = {
        "GOOGLE_SHEET_ID": "sheet-abc",
        "TELEGRAM_BOT_TOKEN": "123:secret",
        "TELEGRAM_CHANNEL_ID": "-100prod",
        "TELEGRAM_TEST_CHANNEL_ID": "-100test",
    }

    cfg_test = load_config(environ={**base_env, "TELEDRAM_ENV": "test"})
    assert cfg_test.env == "test"
    assert cfg_test.sheet_tab == "Day Test"
    assert cfg_test.channel_id == "-100test"

    cfg_prod = load_config(environ={**base_env, "TELEDRAM_ENV": "prod"})
    assert cfg_prod.env == "prod"
    assert cfg_prod.sheet_tab == "Day"
    assert cfg_prod.channel_id == "-100prod"


def test_load_config_test_falls_back_to_main_channel() -> None:
    cfg = load_config(
        environ={
            "TELEDRAM_ENV": "test",
            "GOOGLE_SHEET_ID": "sheet-abc",
            "TELEGRAM_BOT_TOKEN": "123:secret",
            "TELEGRAM_CHANNEL_ID": "-100main",
        }
    )
    assert cfg.sheet_tab == "Day Test"
    assert cfg.channel_id == "-100main"


def test_load_config_cli_overrides_and_dry_run() -> None:
    now = datetime(2026, 11, 29, 21, 0, tzinfo=LONDON_TZ)
    cfg = load_config(
        environ={},
        env_override="prod",
        sheet_id_override="sheet-cli",
        test_date_override="12 Dec",
        dry_run_override=True,
        now=now,
    )
    assert cfg.env == "prod"
    assert cfg.sheet_id == "sheet-cli"
    assert cfg.sheet_tab == "Day"
    assert cfg.test_date == date(2026, 12, 12)
    assert cfg.dry_run is True
    assert cfg.bot_token is None


def test_load_config_all_days_requires_dry_run() -> None:
    with pytest.raises(ConfigError, match="--dry-run"):
        load_config(
            environ={
                "GOOGLE_SHEET_ID": "sheet-abc",
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_CHANNEL_ID": "-1001",
            },
            all_days=True,
        )


def test_load_config_forum_topic_thread_ids() -> None:
    base_env = {
        "GOOGLE_SHEET_ID": "sheet-abc",
        "TELEGRAM_BOT_TOKEN": "123:secret",
        "TELEGRAM_CHANNEL_ID": "-100group",
        "TELEGRAM_THREAD_ID": "10",
        "TELEGRAM_TEST_THREAD_ID": "42",
    }

    cfg_test = load_config(environ={**base_env, "TELEDRAM_ENV": "test"})
    assert cfg_test.channel_id == "-100group"
    assert cfg_test.thread_id == 42

    cfg_prod = load_config(environ={**base_env, "TELEDRAM_ENV": "prod"})
    assert cfg_prod.channel_id == "-100group"
    assert cfg_prod.thread_id == 10

    # Same chat without TELEGRAM_TEST_THREAD_ID falls back to TELEGRAM_THREAD_ID
    same_chat_env = {
        "GOOGLE_SHEET_ID": "sheet-abc",
        "TELEGRAM_BOT_TOKEN": "123:secret",
        "TELEGRAM_CHANNEL_ID": "-100group",
        "TELEGRAM_THREAD_ID": "10",
        "TELEDRAM_ENV": "test",
    }
    assert load_config(environ=same_chat_env).thread_id == 10

    # Separate test channel does NOT inherit prod TELEGRAM_THREAD_ID
    separate_test_chat_env = {
        **same_chat_env,
        "TELEGRAM_TEST_CHANNEL_ID": "-100other",
    }
    assert load_config(environ=separate_test_chat_env).thread_id is None


@pytest.mark.parametrize("bad_thread", ["abc", "0", "-5"])
def test_load_config_invalid_thread_id(bad_thread: str) -> None:
    with pytest.raises(ConfigError, match="positive integer"):
        load_config(
            environ={
                "GOOGLE_SHEET_ID": "sheet-abc",
                "TELEGRAM_BOT_TOKEN": "123:secret",
                "TELEGRAM_CHANNEL_ID": "-100group",
                "TELEGRAM_THREAD_ID": bad_thread,
            }
        )


def test_config_repr_hides_bot_token() -> None:
    secret = "999999:SUPER_SECRET_TOKEN"
    cfg = load_config(
        environ={
            "GOOGLE_SHEET_ID": "sheet-abc",
            "TELEGRAM_BOT_TOKEN": secret,
            "TELEGRAM_CHANNEL_ID": "-100group",
        }
    )
    assert secret not in repr(cfg)
    assert "bot_token" not in repr(cfg)


@pytest.mark.parametrize(
    "bad_sheet_id",
    ["..", "../other", "abc/def", "sheet?key=1", "sheet id", "sheet#frag"],
)
def test_load_config_rejects_invalid_sheet_id(bad_sheet_id: str) -> None:
    with pytest.raises(ConfigError, match="GOOGLE_SHEET_ID"):
        load_config(
            environ={
                "GOOGLE_SHEET_ID": bad_sheet_id,
                "TELEGRAM_BOT_TOKEN": "123:secret",
                "TELEGRAM_CHANNEL_ID": "-100group",
            }
        )


def test_load_config_log_channel_and_thread_prod_vs_test() -> None:
    base_env = {
        "GOOGLE_SHEET_ID": "sheet-abc",
        "TELEGRAM_BOT_TOKEN": "123:secret",
        "TELEGRAM_CHANNEL_ID": "-100group",
        "TELEGRAM_THREAD_ID": "100",
        "TELEGRAM_TEST_THREAD_ID": "200",
        "TELEGRAM_LOG_THREAD_ID": "300",
    }

    # Prod posts compact log to same supergroup on TELEGRAM_LOG_THREAD_ID
    cfg_prod = load_config(environ={**base_env, "TELEDRAM_ENV": "prod"})
    assert cfg_prod.log_channel_id == "-100group"
    assert cfg_prod.log_thread_id == 300

    # Test does NOT write to the prod log topic by default
    cfg_test = load_config(environ={**base_env, "TELEDRAM_ENV": "test"})
    assert cfg_test.log_channel_id is None
    assert cfg_test.log_thread_id is None

    # Explicit test log thread override works in test mode
    cfg_test_log = load_config(
        environ={**base_env, "TELEDRAM_ENV": "test", "TELEGRAM_TEST_LOG_THREAD_ID": "200"}
    )
    assert cfg_test_log.log_channel_id == "-100group"
    assert cfg_test_log.log_thread_id == 200

    # Explicit separate prod log channel works without a thread ID
    cfg_separate_log = load_config(
        environ={
            "GOOGLE_SHEET_ID": "sheet-abc",
            "TELEGRAM_BOT_TOKEN": "123:secret",
            "TELEGRAM_CHANNEL_ID": "-100group",
            "TELEGRAM_LOG_CHANNEL_ID": "-100logchan",
            "TELEDRAM_ENV": "prod",
        }
    )
    assert cfg_separate_log.log_channel_id == "-100logchan"
    assert cfg_separate_log.log_thread_id is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", date(2026, 12, 1)),
        ("1 Dec", date(2026, 12, 1)),
        ("24", date(2026, 12, 24)),
        ("2026-12-01", date(2026, 12, 1)),
    ],
)
def test_parse_unspoiler_day_valid(raw: str, expected: date) -> None:
    from teledram.config import parse_unspoiler_day

    assert parse_unspoiler_day(raw, default_year=2026) == expected


@pytest.mark.parametrize("raw", ["", "0", "25", "25 Dec", "2026-12-25", "12 Jan"])
def test_parse_unspoiler_day_invalid(raw: str) -> None:
    from teledram.config import parse_unspoiler_day

    with pytest.raises(ConfigError):
        parse_unspoiler_day(raw, default_year=2026)


def test_load_config_unspoiler_day_and_conflicts() -> None:
    now = datetime(2026, 12, 3, 15, 0, tzinfo=LONDON_TZ)
    cfg = load_config(
        environ={
            "GOOGLE_SHEET_ID": "sheet-abc",
            "TELEGRAM_BOT_TOKEN": "123:secret",
            "TELEGRAM_CHANNEL_ID": "-100group",
            "TELEDRAM_UNSPOILER_DAY": "1",
        },
        now=now,
    )
    assert cfg.unspoiler_day == date(2026, 12, 1)

    with pytest.raises(ConfigError, match="--test-date"):
        load_config(
            environ={
                "GOOGLE_SHEET_ID": "sheet-abc",
                "TELEGRAM_BOT_TOKEN": "123:secret",
                "TELEGRAM_CHANNEL_ID": "-100group",
            },
            test_date_override="3 Dec",
            unspoiler_day_override="1",
            now=now,
        )

    with pytest.raises(ConfigError, match="--all-days"):
        load_config(
            environ={"GOOGLE_SHEET_ID": "sheet-abc"},
            unspoiler_day_override="1",
            dry_run_override=True,
            all_days=True,
            now=now,
        )


def test_load_config_remove_spoilers_defaults_false_and_overrides() -> None:
    base_env = {
        "GOOGLE_SHEET_ID": "sheet-abc",
        "TELEGRAM_BOT_TOKEN": "123:secret",
        "TELEGRAM_CHANNEL_ID": "-100group",
    }

    assert load_config(environ=base_env).remove_spoilers is False
    assert (
        load_config(environ={**base_env, "TELEDRAM_REMOVE_SPOILERS": "true"}).remove_spoilers
        is True
    )
    assert (
        load_config(environ={**base_env, "TELEDRAM_REMOVE_SPOILERS": "false"}).remove_spoilers
        is False
    )
    assert (
        load_config(
            environ={**base_env, "TELEDRAM_REMOVE_SPOILERS": "true"},
            remove_spoilers_override=False,
        ).remove_spoilers
        is False
    )
    assert (
        load_config(
            environ=base_env,
            remove_spoilers_override=True,
        ).remove_spoilers
        is True
    )
