"""The daily prediction run writes only new and pending rows; backfill is an explicit --start/--end."""
from __future__ import annotations

from datetime import date

import pandas as pd

from technical_analysis_service.scripts.daily_NIFTY.daily_nifty_prediction import (
    REFRESH_LOOKBACK_DAYS,
    refresh_start,
    rows_to_refresh,
)


def _frame(*days: str) -> pd.DataFrame:
    return pd.DataFrame({"signal_date": [date.fromisoformat(d) for d in days]})


def test_writes_the_pending_row_and_every_new_day_but_not_settled_history() -> None:
    df = _frame("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28")
    first = refresh_start(pending_min=date(2026, 12, 24), stored_max=date(2026, 12, 24))
    assert rows_to_refresh(df, first)["signal_date"].astype(str).tolist() == ["2026-12-24", "2026-12-28"]


def test_with_nothing_pending_only_new_days_are_written() -> None:
    df = _frame("2026-12-23", "2026-12-24", "2026-12-28")
    first = refresh_start(pending_min=None, stored_max=date(2026, 12, 24))
    assert rows_to_refresh(df, first)["signal_date"].astype(str).tolist() == ["2026-12-28"]


def test_missed_runs_catch_up_from_the_oldest_pending_row() -> None:
    df = _frame("2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23")
    first = refresh_start(pending_min=date(2026, 12, 21), stored_max=date(2026, 12, 22))
    assert rows_to_refresh(df, first)["signal_date"].astype(str).tolist() == ["2026-12-21", "2026-12-22", "2026-12-23"]


def test_an_old_row_that_never_grades_cannot_pull_the_write_back_into_history() -> None:
    first = refresh_start(pending_min=date(2025, 3, 3), stored_max=date(2026, 12, 24))
    assert first == pd.Timestamp("2026-12-24") - pd.Timedelta(days=REFRESH_LOOKBACK_DAYS)


def test_an_empty_table_gets_everything() -> None:
    df = _frame("2026-12-23", "2026-12-24")
    assert refresh_start(pending_min=None, stored_max=None) is None
    assert len(rows_to_refresh(df, None)) == 2
