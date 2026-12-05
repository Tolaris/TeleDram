"""CLI and Cloud Run Job entrypoint for TeleDram."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import quote

from teledram.cloudlog import (
    CloudLogError,
    PreviousLogRecord,
    PreviousMainMessagesRecord,
    find_log_message_for_date,
    find_main_messages_for_date,
    find_previous_log_message,
    find_previous_main_messages,
)
from teledram.config import LONDON_TZ, Config, ConfigError, load_config
from teledram.facts import select_fact
from teledram.sheets import DayEntry, SheetError, fetch_sheet_entries, get_entry_for_day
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


@dataclass(frozen=True, slots=True)
class PreviousMainEdits:
    day: int
    selection_message_id: int | None = None
    selection_text: str | None = None
    tasting_notes_message_id: int | None = None
    tasting_notes_text: str | None = None


def log_event(severity: str, message: str, **fields: object) -> None:
    """Emit structured JSON logs compatible with Google Cloud Logging."""
    record: dict[str, object] = {
        "severity": severity,
        "message": message,
        **fields,
    }
    print(json.dumps(record, ensure_ascii=False), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="teledram",
        description="Post daily December whisky selections and non-repeating facts to Telegram.",
    )
    parser.add_argument(
        "--env",
        choices=["test", "prod"],
        default=None,
        help="Environment mode ('test' reads 'Day Test', 'prod' reads 'Day').",
    )
    parser.add_argument(
        "--sheet-id",
        default=None,
        help="Google Spreadsheet ID (overrides GOOGLE_SHEET_ID env var).",
    )
    parser.add_argument(
        "--sheet-tab",
        default=None,
        help="Explicit Google Sheet tab name override.",
    )
    parser.add_argument(
        "--channel-id",
        default=None,
        help="Telegram channel/group ID override (@username or -100...).",
    )
    parser.add_argument(
        "--thread-id",
        default=None,
        help="Optional Telegram forum topic message_thread_id override.",
    )
    parser.add_argument(
        "--log-channel-id",
        default=None,
        help="Optional Telegram channel/group ID override for the compact daily log.",
    )
    parser.add_argument(
        "--log-thread-id",
        default=None,
        help="Optional Telegram forum topic message_thread_id override for the compact daily log.",
    )
    parser.add_argument(
        "--test-date",
        default=None,
        help=(
            "Simulate a specific December day (1-25) right now "
            "(e.g. '12 Dec', '25 Dec', '2026-12-12', or '12')."
        ),
    )
    parser.add_argument(
        "--unspoiler-day",
        default=None,
        help=(
            "Remove spoiler tags from all messages posted for a specific December day (1-24) "
            "without posting any new messages (e.g. '1', '1 Dec', or '2026-12-01')."
        ),
    )
    parser.add_argument(
        "--remove-spoilers",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Remove the previous day's spoilers when posting "
            "(overrides TELEDRAM_REMOVE_SPOILERS; default: false)."
        ),
    )
    parser.add_argument(
        "--fact-seed",
        default=None,
        help="Deterministic shuffle seed for whisky facts.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=None,
        help="Read the sheet and log formatted messages without calling Telegram.",
    )
    parser.add_argument(
        "--all-days",
        action="store_true",
        default=False,
        help="Preview all 24 December days plus Christmas Day (requires --dry-run).",
    )
    return parser


def _resolve_target_date(config: Config, now: datetime) -> tuple[date | None, bool]:
    """Return (target_date, is_test_mode). Returns (None, False) if outside Dec 1-25."""
    if config.test_date is not None:
        return config.test_date, True

    london_today = now.astimezone(LONDON_TZ).date()
    if london_today.month == 12 and 1 <= london_today.day <= 25:
        return london_today, False
    return None, False


def _resolve_previous_main_edits(
    *,
    config: Config,
    target_date: date,
    is_test_mode: bool,
    entries: dict[int, DayEntry],
    previous_main_finder: Callable[[Config, date], PreviousMainMessagesRecord | None],
    exact_day: bool = False,
) -> PreviousMainEdits | None:
    """Find main-topic message IDs to un-spoiler and build their plain replacement text."""
    if config.channel_id is None or (not exact_day and target_date.day <= 1):
        return None

    try:
        prev_record = previous_main_finder(config, target_date)
    except CloudLogError as exc:
        log_event(
            "WARNING",
            "Failed to query Cloud Logging for previous whisky messages; skipping unspoiler.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            channel_id=config.channel_id,
            thread_id=config.thread_id,
            error=str(exc),
        )
        return None

    if prev_record is None:
        log_event(
            "INFO",
            "No previous whisky main messages found to unspoiler; skipping.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            channel_id=config.channel_id,
            thread_id=config.thread_id,
        )
        return None

    prev_entry = entries.get(prev_record.day)
    if prev_entry is None:
        log_event(
            "WARNING",
            "Previous day entry missing in sheet; skipping main unspoiler.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            channel_id=config.channel_id,
            thread_id=config.thread_id,
            previous_day=prev_record.day,
            previous_selection_message_id=prev_record.selection_message_id,
            previous_tasting_notes_message_id=prev_record.tasting_notes_message_id,
        )
        return None

    sel_msg_id: int | None = None
    sel_text: str | None = None
    if prev_record.selection_message_id is not None:
        if prev_entry.selection and prev_entry.person:
            sel_msg_id = prev_record.selection_message_id
            sel_text = format_unspoilered_selection_message(
                prev_record.day, prev_entry.selection, prev_entry.person
            )
        else:
            log_event(
                "WARNING",
                "Previous day entry incomplete in sheet; skipping selection unspoiler.",
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                channel_id=config.channel_id,
                thread_id=config.thread_id,
                previous_day=prev_record.day,
                previous_selection_message_id=prev_record.selection_message_id,
            )

    tn_msg_id: int | None = None
    tn_text: str | None = None
    if prev_record.tasting_notes_message_id is not None:
        if prev_entry.tasting_notes:
            tn_msg_id = prev_record.tasting_notes_message_id
            tn_text = format_unspoilered_tasting_notes_message(prev_entry.tasting_notes)
        else:
            log_event(
                "WARNING",
                "Previous day tasting notes missing in sheet; skipping tasting notes unspoiler.",
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                channel_id=config.channel_id,
                thread_id=config.thread_id,
                previous_day=prev_record.day,
                previous_tasting_notes_message_id=prev_record.tasting_notes_message_id,
            )

    if sel_msg_id is None and tn_msg_id is None:
        return None

    return PreviousMainEdits(
        day=prev_record.day,
        selection_message_id=sel_msg_id,
        selection_text=sel_text,
        tasting_notes_message_id=tn_msg_id,
        tasting_notes_text=tn_text,
    )


def _resolve_previous_log_edit(
    *,
    config: Config,
    target_date: date,
    is_test_mode: bool,
    entries: dict[int, DayEntry],
    previous_log_finder: Callable[[Config, date], PreviousLogRecord | None],
    exact_day: bool = False,
) -> tuple[PreviousLogRecord, str] | None:
    """Find the log message ID to un-spoiler and build its un-spoilered text, or None to skip."""
    if config.log_channel_id is None or (not exact_day and target_date.day <= 1):
        return None

    try:
        prev_record = previous_log_finder(config, target_date)
    except CloudLogError as exc:
        log_event(
            "WARNING",
            "Failed to query Cloud Logging for previous whisky log message; skipping unspoiler.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            log_channel_id=config.log_channel_id,
            log_thread_id=config.log_thread_id,
            error=str(exc),
        )
        return None

    if prev_record is None:
        log_event(
            "INFO",
            "No previous whisky log message found to unspoiler; skipping.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            log_channel_id=config.log_channel_id,
            log_thread_id=config.log_thread_id,
        )
        return None

    prev_entry = entries.get(prev_record.day)
    if prev_entry is None or not prev_entry.selection or not prev_entry.person:
        log_event(
            "WARNING",
            "Previous day entry missing or incomplete in sheet; skipping unspoiler.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            log_channel_id=config.log_channel_id,
            log_thread_id=config.log_thread_id,
            previous_day=prev_record.day,
            previous_log_message_id=prev_record.message_id,
        )
        return None

    unspoilered = format_unspoilered_log_message(
        prev_record.day, prev_entry.selection, prev_entry.person
    )
    return prev_record, unspoilered


def _apply_previous_main_unspoilers(
    *,
    telegram: TelegramClient,
    config: Config,
    target_date: date,
    is_test_mode: bool,
    entries: dict[int, DayEntry],
    previous_main_finder: Callable[[Config, date], PreviousMainMessagesRecord | None],
    exact_day: bool = False,
) -> None:
    """Edit main-topic spoilered messages to remove their spoilers."""
    if config.channel_id is None:
        return

    prev_edits = _resolve_previous_main_edits(
        config=config,
        target_date=target_date,
        is_test_mode=is_test_mode,
        entries=entries,
        previous_main_finder=previous_main_finder,
        exact_day=exact_day,
    )
    if prev_edits is None:
        return

    if prev_edits.selection_message_id is not None and prev_edits.selection_text is not None:
        try:
            edited = telegram.edit_message_text(
                config.channel_id,
                prev_edits.selection_message_id,
                prev_edits.selection_text,
            )
        except TelegramAPIError as exc:
            log_event(
                "WARNING",
                "Failed to unspoiler previous whisky selection message; continuing.",
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                channel_id=config.channel_id,
                thread_id=config.thread_id,
                previous_day=prev_edits.day,
                previous_selection_message_id=prev_edits.selection_message_id,
                error=str(exc),
            )
        else:
            log_event(
                "INFO",
                (
                    "Unspoilered previous whisky selection message."
                    if edited
                    else "Previous whisky selection message was already unspoilered."
                ),
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                channel_id=config.channel_id,
                thread_id=config.thread_id,
                previous_day=prev_edits.day,
                previous_selection_message_id=prev_edits.selection_message_id,
                edited=edited,
            )

    if (
        prev_edits.tasting_notes_message_id is not None
        and prev_edits.tasting_notes_text is not None
    ):
        try:
            edited = telegram.edit_message_text(
                config.channel_id,
                prev_edits.tasting_notes_message_id,
                prev_edits.tasting_notes_text,
            )
        except TelegramAPIError as exc:
            log_event(
                "WARNING",
                "Failed to unspoiler previous whisky tasting notes message; continuing.",
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                channel_id=config.channel_id,
                thread_id=config.thread_id,
                previous_day=prev_edits.day,
                previous_tasting_notes_message_id=prev_edits.tasting_notes_message_id,
                error=str(exc),
            )
        else:
            log_event(
                "INFO",
                (
                    "Unspoilered previous whisky tasting notes message."
                    if edited
                    else "Previous whisky tasting notes message was already unspoilered."
                ),
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                channel_id=config.channel_id,
                thread_id=config.thread_id,
                previous_day=prev_edits.day,
                previous_tasting_notes_message_id=prev_edits.tasting_notes_message_id,
                edited=edited,
            )


def _apply_previous_log_unspoiler(
    *,
    telegram: TelegramClient,
    config: Config,
    target_date: date,
    is_test_mode: bool,
    entries: dict[int, DayEntry],
    previous_log_finder: Callable[[Config, date], PreviousLogRecord | None],
    exact_day: bool = False,
) -> None:
    """Edit the compact log message to remove its spoiler."""
    if config.log_channel_id is None:
        return

    prev_edit = _resolve_previous_log_edit(
        config=config,
        target_date=target_date,
        is_test_mode=is_test_mode,
        entries=entries,
        previous_log_finder=previous_log_finder,
        exact_day=exact_day,
    )
    if prev_edit is None:
        return

    prev_record, unspoilered_text = prev_edit
    try:
        edited = telegram.edit_message_text(
            config.log_channel_id,
            prev_record.message_id,
            unspoilered_text,
        )
    except TelegramAPIError as exc:
        log_event(
            "WARNING",
            "Failed to unspoiler previous whisky log message; continuing.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            log_channel_id=config.log_channel_id,
            log_thread_id=config.log_thread_id,
            previous_day=prev_record.day,
            previous_log_message_id=prev_record.message_id,
            error=str(exc),
        )
    else:
        log_event(
            "INFO",
            (
                "Unspoilered previous whisky log message."
                if edited
                else "Previous whisky log message was already unspoilered."
            ),
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            log_channel_id=config.log_channel_id,
            log_thread_id=config.log_thread_id,
            previous_day=prev_record.day,
            previous_log_message_id=prev_record.message_id,
            edited=edited,
        )


def _add_previous_main_edits_to_dry_run(
    dry_run_fields: dict[str, object],
    prev_edits: PreviousMainEdits | None,
) -> None:
    if prev_edits is None:
        return
    dry_run_fields["previous_main_day"] = prev_edits.day
    if prev_edits.selection_message_id is not None and prev_edits.selection_text is not None:
        dry_run_fields["previous_selection_message_id"] = prev_edits.selection_message_id
        dry_run_fields["previous_selection_unspoilered_text"] = prev_edits.selection_text
    if (
        prev_edits.tasting_notes_message_id is not None
        and prev_edits.tasting_notes_text is not None
    ):
        dry_run_fields["previous_tasting_notes_message_id"] = prev_edits.tasting_notes_message_id
        dry_run_fields["previous_tasting_notes_unspoilered_text"] = prev_edits.tasting_notes_text


def run(
    config: Config,
    *,
    now: datetime | None = None,
    sheet_fetcher: Callable[[str, str], dict[int, DayEntry]] | None = None,
    telegram_client_factory: Callable[[str], TelegramClient] | None = None,
    previous_log_finder: Callable[[Config, date], PreviousLogRecord | None] | None = None,
    previous_main_finder: Callable[[Config, date], PreviousMainMessagesRecord | None] | None = None,
) -> int:
    """Execute one TeleDram run and return process exit code."""
    london_now = (now or datetime.now(tz=LONDON_TZ)).astimezone(LONDON_TZ)
    fetch_fn = sheet_fetcher or (lambda sid, tab: fetch_sheet_entries(sid, tab))
    find_prev_log_fn = previous_log_finder or (
        lambda cfg, tdate: find_previous_log_message(
            project_id=cfg.gcp_project_id,
            env=cfg.env,
            target_date=tdate,
            log_channel_id=cfg.log_channel_id or "",
            log_thread_id=cfg.log_thread_id,
        )
    )
    find_prev_main_fn = previous_main_finder or (
        lambda cfg, tdate: find_previous_main_messages(
            project_id=cfg.gcp_project_id,
            env=cfg.env,
            target_date=tdate,
            channel_id=cfg.channel_id or "",
            thread_id=cfg.thread_id,
        )
    )

    if config.unspoiler_day is not None:
        target_date = config.unspoiler_day
        find_exact_log_fn = previous_log_finder or (
            lambda cfg, tdate: find_log_message_for_date(
                project_id=cfg.gcp_project_id,
                env=cfg.env,
                target_date=tdate,
                log_channel_id=cfg.log_channel_id or "",
                log_thread_id=cfg.log_thread_id,
            )
        )
        find_exact_main_fn = previous_main_finder or (
            lambda cfg, tdate: find_main_messages_for_date(
                project_id=cfg.gcp_project_id,
                env=cfg.env,
                target_date=tdate,
                channel_id=cfg.channel_id or "",
                thread_id=cfg.thread_id,
            )
        )
        entries = fetch_fn(config.sheet_id, config.sheet_tab)
        log_enabled = config.log_channel_id is not None or config.log_thread_id is not None

        if config.dry_run:
            dry_run_fields: dict[str, object] = {
                "env": config.env,
                "tab": config.sheet_tab,
                "target_date": target_date.isoformat(),
                "unspoiler_day": target_date.isoformat(),
                "dry_run": True,
                "channel_id": config.channel_id,
                "thread_id": config.thread_id,
            }
            main_edits = _resolve_previous_main_edits(
                config=config,
                target_date=target_date,
                is_test_mode=False,
                entries=entries,
                previous_main_finder=find_exact_main_fn,
                exact_day=True,
            )
            _add_previous_main_edits_to_dry_run(dry_run_fields, main_edits)
            if log_enabled:
                dry_run_fields["log_channel_id"] = config.log_channel_id
                dry_run_fields["log_thread_id"] = config.log_thread_id
                log_edit = _resolve_previous_log_edit(
                    config=config,
                    target_date=target_date,
                    is_test_mode=False,
                    entries=entries,
                    previous_log_finder=find_exact_log_fn,
                    exact_day=True,
                )
                if log_edit is not None:
                    log_record, unspoilered_text = log_edit
                    dry_run_fields["previous_log_day"] = log_record.day
                    dry_run_fields["previous_log_message_id"] = log_record.message_id
                    dry_run_fields["previous_log_unspoilered_text"] = unspoilered_text
            log_event("INFO", "Dry run complete (no messages sent to Telegram).", **dry_run_fields)
            return 0

        assert config.bot_token is not None
        assert config.channel_id is not None

        client_factory = telegram_client_factory or (lambda token: TelegramClient(token))
        with client_factory(config.bot_token) as telegram:
            _apply_previous_main_unspoilers(
                telegram=telegram,
                config=config,
                target_date=target_date,
                is_test_mode=False,
                entries=entries,
                previous_main_finder=find_exact_main_fn,
                exact_day=True,
            )
            if log_enabled and config.log_channel_id is not None:
                _apply_previous_log_unspoiler(
                    telegram=telegram,
                    config=config,
                    target_date=target_date,
                    is_test_mode=False,
                    entries=entries,
                    previous_log_finder=find_exact_log_fn,
                    exact_day=True,
                )
        return 0

    if config.all_days:
        entries = fetch_fn(config.sheet_id, config.sheet_tab)
        preview_year = config.test_date.year if config.test_date else london_now.year
        for day in range(1, 25):
            entry = entries.get(day)
            fact = select_fact(year=preview_year, day=day, seed=config.fact_seed)
            fact_message = format_fact_message(fact.text)
            if entry is None:
                log_event(
                    "WARNING",
                    "Missing row in sheet for preview day",
                    env=config.env,
                    tab=config.sheet_tab,
                    date=f"{preview_year:04d}-12-{day:02d}",
                    fact_index=fact.index,
                    fact=fact_message,
                )
                continue
            if not entry.show:
                log_event(
                    "INFO",
                    "Preview day skipped (Show? disabled)",
                    env=config.env,
                    tab=config.sheet_tab,
                    date=f"{preview_year:04d}-12-{day:02d}",
                    skipped=True,
                    reason="show_flag_disabled",
                    fact_index=fact.index,
                )
                continue
            reveal_msg = format_selection_message(day, entry.selection, entry.person)
            preview_fields: dict[str, object] = {
                "env": config.env,
                "tab": config.sheet_tab,
                "date": f"{preview_year:04d}-12-{day:02d}",
                "message_1_html": reveal_msg,
                "message_2_fact": fact_message,
                "fact_index": fact.index,
            }
            if entry.tasting_notes:
                preview_fields["tasting_notes_html"] = format_tasting_notes_message(
                    entry.tasting_notes
                )
            if config.log_channel_id is not None or config.log_thread_id is not None:
                preview_fields["log_message_html"] = format_log_message(
                    day, entry.selection, entry.person
                )
            log_event("INFO", "Dry-run preview", **preview_fields)
        log_event(
            "INFO",
            "Dry-run preview",
            env=config.env,
            tab=config.sheet_tab,
            date=f"{preview_year:04d}-12-25",
            christmas_message=CHRISTMAS_FAREWELL_MESSAGE,
        )
        return 0

    target_date, is_test_mode = _resolve_target_date(config, london_now)
    if target_date is None:
        log_event(
            "INFO",
            "Skipping execution: current Europe/London date is outside December 1-25.",
            env=config.env,
            tab=config.sheet_tab,
            london_date=london_now.date().isoformat(),
            skipped=True,
            reason="outside_advent_window",
        )
        return 0

    log_enabled = config.log_channel_id is not None or config.log_thread_id is not None

    if target_date.day == 25:
        entries = fetch_fn(config.sheet_id, config.sheet_tab) if config.remove_spoilers else {}
        if config.dry_run:
            dry_run_fields: dict[str, object] = {
                "env": config.env,
                "tab": config.sheet_tab,
                "target_date": target_date.isoformat(),
                "test_mode": is_test_mode,
                "dry_run": True,
                "remove_spoilers": config.remove_spoilers,
                "channel_id": config.channel_id,
                "thread_id": config.thread_id,
                "christmas_message": CHRISTMAS_FAREWELL_MESSAGE,
            }
            if config.remove_spoilers:
                prev_main_edits = _resolve_previous_main_edits(
                    config=config,
                    target_date=target_date,
                    is_test_mode=is_test_mode,
                    entries=entries,
                    previous_main_finder=find_prev_main_fn,
                )
                _add_previous_main_edits_to_dry_run(dry_run_fields, prev_main_edits)
            if log_enabled:
                dry_run_fields["log_channel_id"] = config.log_channel_id
                dry_run_fields["log_thread_id"] = config.log_thread_id
                if config.remove_spoilers:
                    prev_log_edit = _resolve_previous_log_edit(
                        config=config,
                        target_date=target_date,
                        is_test_mode=is_test_mode,
                        entries=entries,
                        previous_log_finder=find_prev_log_fn,
                    )
                    if prev_log_edit is not None:
                        prev_record, unspoilered_text = prev_log_edit
                        dry_run_fields["previous_log_day"] = prev_record.day
                        dry_run_fields["previous_log_message_id"] = prev_record.message_id
                        dry_run_fields["previous_log_unspoilered_text"] = unspoilered_text
            log_event("INFO", "Dry run complete (no messages sent to Telegram).", **dry_run_fields)
            return 0

        assert config.bot_token is not None
        assert config.channel_id is not None

        client_factory = telegram_client_factory or (lambda token: TelegramClient(token))
        with client_factory(config.bot_token) as telegram:
            if config.remove_spoilers:
                _apply_previous_main_unspoilers(
                    telegram=telegram,
                    config=config,
                    target_date=target_date,
                    is_test_mode=is_test_mode,
                    entries=entries,
                    previous_main_finder=find_prev_main_fn,
                )
                if log_enabled and config.log_channel_id is not None:
                    _apply_previous_log_unspoiler(
                        telegram=telegram,
                        config=config,
                        target_date=target_date,
                        is_test_mode=is_test_mode,
                        entries=entries,
                        previous_log_finder=find_prev_log_fn,
                    )
            christmas_msg_id = telegram.send_message(
                config.channel_id,
                CHRISTMAS_FAREWELL_MESSAGE,
                message_thread_id=config.thread_id,
            )
            log_event(
                "INFO",
                "Posted Christmas farewell message.",
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                channel_id=config.channel_id,
                thread_id=config.thread_id,
                christmas_message_id=christmas_msg_id,
            )
        return 0

    entries = fetch_fn(config.sheet_id, config.sheet_tab)
    entry = get_entry_for_day(entries, target_date.day)

    if not entry.show:
        log_event(
            "INFO",
            "Skipping execution: Show? posting gate is not enabled for this day.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            skipped=True,
            reason="show_flag_disabled",
        )
        return 0

    reveal_html = format_selection_message(target_date.day, entry.selection, entry.person)
    tasting_notes_html = (
        format_tasting_notes_message(entry.tasting_notes) if entry.tasting_notes else None
    )
    fact = select_fact(year=target_date.year, day=target_date.day, seed=config.fact_seed)
    fact_message = format_fact_message(fact.text)
    log_html = (
        format_log_message(target_date.day, entry.selection, entry.person)
        if log_enabled
        else None
    )

    if config.dry_run:
        dry_run_fields = {
            "env": config.env,
            "tab": config.sheet_tab,
            "target_date": target_date.isoformat(),
            "test_mode": is_test_mode,
            "dry_run": True,
            "remove_spoilers": config.remove_spoilers,
            "channel_id": config.channel_id,
            "thread_id": config.thread_id,
            "message_1_html": reveal_html,
            "message_2_fact": fact_message,
            "fact_index": fact.index,
        }
        if tasting_notes_html is not None:
            dry_run_fields["tasting_notes_html"] = tasting_notes_html
        if config.remove_spoilers:
            prev_main_edits = _resolve_previous_main_edits(
                config=config,
                target_date=target_date,
                is_test_mode=is_test_mode,
                entries=entries,
                previous_main_finder=find_prev_main_fn,
            )
            _add_previous_main_edits_to_dry_run(dry_run_fields, prev_main_edits)
        if log_html is not None:
            dry_run_fields["log_channel_id"] = config.log_channel_id
            dry_run_fields["log_thread_id"] = config.log_thread_id
            dry_run_fields["log_message_html"] = log_html
            if config.remove_spoilers:
                prev_edit = _resolve_previous_log_edit(
                    config=config,
                    target_date=target_date,
                    is_test_mode=is_test_mode,
                    entries=entries,
                    previous_log_finder=find_prev_log_fn,
                )
                if prev_edit is not None:
                    prev_record, unspoilered_text = prev_edit
                    dry_run_fields["previous_log_day"] = prev_record.day
                    dry_run_fields["previous_log_message_id"] = prev_record.message_id
                    dry_run_fields["previous_log_unspoilered_text"] = unspoilered_text
        log_event("INFO", "Dry run complete (no messages sent to Telegram).", **dry_run_fields)
        return 0

    assert config.bot_token is not None
    assert config.channel_id is not None

    client_factory = telegram_client_factory or (lambda token: TelegramClient(token))
    with client_factory(config.bot_token) as telegram:
        if config.remove_spoilers:
            _apply_previous_main_unspoilers(
                telegram=telegram,
                config=config,
                target_date=target_date,
                is_test_mode=is_test_mode,
                entries=entries,
                previous_main_finder=find_prev_main_fn,
            )

        msg1_id = telegram.send_message(
            config.channel_id,
            reveal_html,
            parse_mode="HTML",
            message_thread_id=config.thread_id,
        )
        log_event(
            "INFO",
            "Posted whisky selection message.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            channel_id=config.channel_id,
            thread_id=config.thread_id,
            message_1_id=msg1_id,
        )

        tasting_notes_msg_id: int | None = None
        if tasting_notes_html is not None:
            tasting_notes_msg_id = telegram.send_message(
                config.channel_id,
                tasting_notes_html,
                parse_mode="HTML",
                message_thread_id=config.thread_id,
            )
            log_event(
                "INFO",
                "Posted whisky tasting notes message.",
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                channel_id=config.channel_id,
                thread_id=config.thread_id,
                message_1_id=msg1_id,
                tasting_notes_message_id=tasting_notes_msg_id,
            )

        msg2_id = telegram.send_message(
            config.channel_id,
            fact_message,
            message_thread_id=config.thread_id,
        )
        log_event(
            "INFO",
            "Posted whisky fact message.",
            env=config.env,
            tab=config.sheet_tab,
            target_date=target_date.isoformat(),
            test_mode=is_test_mode,
            channel_id=config.channel_id,
            thread_id=config.thread_id,
            message_1_id=msg1_id,
            tasting_notes_message_id=tasting_notes_msg_id,
            message_2_id=msg2_id,
            fact_index=fact.index,
        )

        if log_html is not None and config.log_channel_id is not None:
            if config.remove_spoilers:
                _apply_previous_log_unspoiler(
                    telegram=telegram,
                    config=config,
                    target_date=target_date,
                    is_test_mode=is_test_mode,
                    entries=entries,
                    previous_log_finder=find_prev_log_fn,
                )

            log_msg_id = telegram.send_message(
                config.log_channel_id,
                log_html,
                parse_mode="HTML",
                message_thread_id=config.log_thread_id,
            )
            log_event(
                "INFO",
                "Posted whisky log message.",
                env=config.env,
                tab=config.sheet_tab,
                target_date=target_date.isoformat(),
                test_mode=is_test_mode,
                log_channel_id=config.log_channel_id,
                log_thread_id=config.log_thread_id,
                log_message_id=log_msg_id,
            )

    return 0


def _redact_secrets(text: str, secrets: Sequence[str | None]) -> str:
    redacted = text
    for secret in secrets:
        if not secret:
            continue
        redacted = redacted.replace(secret, "<REDACTED>")
        encoded = quote(secret, safe="")
        if encoded != secret:
            redacted = redacted.replace(encoded, "<REDACTED>")
    return redacted


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config: Config | None = None
    try:
        config = load_config(
            env_override=args.env,
            sheet_id_override=args.sheet_id,
            sheet_tab_override=args.sheet_tab,
            channel_id_override=args.channel_id,
            thread_id_override=args.thread_id,
            log_channel_id_override=args.log_channel_id,
            log_thread_id_override=args.log_thread_id,
            test_date_override=args.test_date,
            unspoiler_day_override=args.unspoiler_day,
            remove_spoilers_override=args.remove_spoilers,
            fact_seed_override=args.fact_seed,
            dry_run_override=True if args.dry_run else None,
            all_days=args.all_days,
        )
        return run(config)
    except (ConfigError, SheetError, TelegramAPIError, ValueError) as exc:
        secrets = (
            config.bot_token if config is not None else None,
            os.environ.get("TELEGRAM_BOT_TOKEN"),
        )
        log_event("ERROR", _redact_secrets(str(exc), secrets), error_type=type(exc).__name__)
        return 1
    except Exception as exc:
        secrets = (
            config.bot_token if config is not None else None,
            os.environ.get("TELEGRAM_BOT_TOKEN"),
        )
        log_event(
            "ERROR",
            f"Unexpected error: {_redact_secrets(str(exc), secrets)}",
            error_type=type(exc).__name__,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
