"""Populate Supabase TradingCalendar for NSE sessions.

Trading days:
  - Up to the latest NIFTY UnderlyingSnapshot date: the dates that have an
    official Kite NIFTY daily candle (includes special sessions).
  - Later dates: exchange_calendars XBOM sessions (optional `calendar` extra).

NIFTY expiries (holiday-shifted to the previous regular trading day):
  - Weekly: Thursday until 2025-08-31, Tuesday from 2025-09-01.
  - Monthly: the last weekly expiry weekday of the month, shifted the same way.

Special sessions: trading days on a weekend, plus weekday Muhurat sessions.
"""
from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, load_environment

import argparse
from datetime import date, timedelta

project_root = SERVICE_ROOT
load_environment()

from technical_analysis_service.common.config import get_settings  # noqa: E402
from technical_analysis_service.data_manager.db.supabase_client import SupabaseDatabaseClient  # noqa: E402

EXCHANGE = "NSE"
TUESDAY_EXPIRY_FROM = date(2025, 9, 1)
THURSDAY, TUESDAY = 3, 1
# Diwali Muhurat sessions held on weekdays that are otherwise exchange holidays.
# Weekend Muhurat sessions are caught by the weekend rule.
WEEKDAY_MUHURAT_SESSIONS = {date(2022, 10, 24), date(2024, 11, 1), date(2025, 10, 21)}


def expiry_weekday(day: date) -> int:
    return TUESDAY if day >= TUESDAY_EXPIRY_FROM else THURSDAY


def is_special_session(day: date, trading_days: set[date]) -> bool:
    return day in trading_days and (day.weekday() >= 5 or day in WEEKDAY_MUHURAT_SESSIONS)


def _shift_to_regular_session(day: date, trading_days: set[date]) -> date | None:
    """Move a scheduled expiry back to the closest earlier regular trading day."""
    floor = day - timedelta(days=7)
    while day > floor:
        if day in trading_days and not is_special_session(day, trading_days):
            return day
        day -= timedelta(days=1)
    return None


def weekly_expiries(start: date, end: date, trading_days: set[date]) -> set[date]:
    expiries: set[date] = set()
    monday = start - timedelta(days=start.weekday())
    while monday <= end:
        expiry = _shift_to_regular_session(monday + timedelta(days=expiry_weekday(monday)), trading_days)
        if expiry and start <= expiry <= end:
            expiries.add(expiry)
        monday += timedelta(days=7)
    return expiries


def monthly_expiries(start: date, end: date, trading_days: set[date]) -> set[date]:
    expiries: set[date] = set()
    for year in range(start.year, end.year + 1):
        for month in range(1, 13):
            scheduled = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
            while scheduled.weekday() != expiry_weekday(scheduled):
                scheduled -= timedelta(days=1)
            expiry = _shift_to_regular_session(scheduled, trading_days)
            if expiry and start <= expiry <= end:
                expiries.add(expiry)
    return expiries


def build_rows(start: date, end: date, trading_days: set[date], notes: dict[date, str]) -> list[dict]:
    weekly = weekly_expiries(start, end, trading_days)
    monthly = monthly_expiries(start, end, trading_days)
    rows: list[dict] = []
    day = start
    while day <= end:
        trading = day in trading_days
        rows.append({
            "calendar_date": day,
            "exchange": EXCHANGE,
            "is_trading_day": trading,
            "is_weekly_expiry": day in weekly,
            "is_monthly_expiry": day in monthly,
            "is_special_session": is_special_session(day, trading_days),
            "notes": notes.get(day) if trading else None,
        })
        day += timedelta(days=1)
    return rows


def snapshot_trading_days(db, underlying: str) -> set[date]:
    with db.conn.cursor() as cur:
        cur.execute('SELECT trade_date FROM "UnderlyingSnapshot" WHERE underlying = %s', (underlying,))
        return {r[0] for r in cur.fetchall()}


def calendar_sessions(start: date, end: date) -> set[date]:
    try:
        import exchange_calendars as xcals
    except ImportError as exc:
        raise SystemExit(
            "exchange-calendars is required for dates after the latest UnderlyingSnapshot.\n"
            "Install it with: pip install exchange-calendars"
        ) from exc
    sessions = xcals.get_calendar("XBOM").sessions_in_range(start.isoformat(), end.isoformat())
    return {s.date() for s in sessions}


def run(start: date, end: date, underlying: str) -> dict[str, int]:
    db = SupabaseDatabaseClient(get_settings())
    db.connect()
    try:
        history = snapshot_trading_days(db, underlying)
        last_history = max(history) if history else start - timedelta(days=1)
        trading_days = {d for d in history if start <= d <= end}
        notes = {d: f"source=kite_{underlying.lower()}_daily" for d in trading_days}
        if end > last_history:
            future = calendar_sessions(max(start, last_history + timedelta(days=1)), end)
            trading_days |= future
            notes.update({d: "source=exchange_calendars" for d in future})
        rows = build_rows(start, end, trading_days, notes)
        upserted = db.upsert_trading_calendar(rows)
    finally:
        db.close()
    return {
        "calendar_rows": len(rows),
        "trading_days": sum(r["is_trading_day"] for r in rows),
        "weekly_expiries": sum(r["is_weekly_expiry"] for r in rows),
        "monthly_expiries": sum(r["is_monthly_expiry"] for r in rows),
        "special_sessions": sum(r["is_special_session"] for r in rows),
        "upserted": upserted,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Populate Supabase TradingCalendar for NSE sessions.")
    parser.add_argument("--start", required=True, help="Start date YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="End date YYYY-MM-DD")
    parser.add_argument("--underlying", default="NIFTY", help="Snapshot underlying for historical sessions. Default: NIFTY")
    args = parser.parse_args()
    print(run(date.fromisoformat(args.start), date.fromisoformat(args.end), args.underlying.upper()))


if __name__ == "__main__":
    main()
