"""
daily_NIFTYGift_snapshot.py — capture GIFT NIFTY 5m snapshots.

Three scheduled modes (run at the times shown):
  --mode pre-open (9:11 AM IST): saves gift_0910 = close of the 9:05-9:10 AM candle
                                 (last completed price before the 09:12 decision)
                                 and gift_0855 = close of the 8:50-8:55 AM candle (big-day flag)
  --mode open   (9:20 AM IST) : saves close_920  = close of the 9:15-9:20 AM candle
  --mode close  (3:20 PM IST) : saves gift_1515  = close of the 3:10-3:15 PM candle

gift_1515 is used the *next morning* as the D-1 reference in:
    gift_gap_pct(D) = gift_920(D) / gift_1515(D-1) - 1
and, for the pre-open decision:
    gift_gap_0910(D) = gift_0910(D) / gift_1515(D-1) - 1

Backfill mode:
  --mode backfill --start YYYY-MM-DD --end YYYY-MM-DD
  Fetches 5m candles from Kite for the date range, extracts all three snapshots
  (gift_0910, close_920, gift_1515), and upserts them into GiftNiftySnapshot.
  Existing non-NULL values are never overwritten with NULL.

Usage:
    python scripts/daily_NIFTY/daily_NIFTYGift_snapshot.py --mode pre-open
    python scripts/daily_NIFTY/daily_NIFTYGift_snapshot.py --mode open
    python scripts/daily_NIFTY/daily_NIFTYGift_snapshot.py --mode close
    python scripts/daily_NIFTY/daily_NIFTYGift_snapshot.py --mode backfill --start 2024-01-01 --end 2026-07-22
"""
from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, load_environment

import argparse
import sys
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

project_root = SERVICE_ROOT
load_environment()

from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.supabase_client import SupabaseDatabaseClient
from technical_analysis_service.data_manager.kite_client import KiteClient
from technical_analysis_service.scripts.Common.schedule_guard import skip_if_weekend

GIFT_NIFTY_TOKEN = 291849
IST = ZoneInfo("Asia/Kolkata")
PRE_OPEN_CANDLE_TIME = dtime(9, 5)  # candle that closes at 9:10 AM → gift_0910
PRE_0855_CANDLE_TIME = dtime(8, 50)  # candle that closes at 8:55 AM → gift_0855 (big-day flag)
PRE_OPEN_READY_TIME = dtime(9, 10)  # earliest time the 9:05 candle is complete
OPEN_CANDLE_TIME  = dtime(9, 15)   # candle that closes at 9:20 AM → gift_920
CLOSE_CANDLE_TIME = dtime(15, 10)  # candle that closes at 3:15 PM → gift_1515
CHUNK_DAYS = 60
RETRY_ATTEMPTS = 5        # live modes: candle may not be published the minute it completes
RETRY_WAIT_SECONDS = 30
# The pre-open run repairs any session in this many past calendar days whose gift_1515 is missing.
CLOSE_REPAIR_LOOKBACK_DAYS = 7


def _candle_at(candles: list[dict], target_time: dtime, trade_date: date) -> dict | None:
    for c in candles:
        ct = c["date"]
        if hasattr(ct, "tzinfo") and ct.tzinfo:
            ct = ct.astimezone(IST).replace(tzinfo=None)
        if ct.time() == target_time and ct.date() == trade_date:
            return c
    return None


def _fetch_candles(kc: KiteClient, from_dt: datetime, to_dt: datetime) -> list[dict]:
    try:
        return kc.kite.historical_data(
            GIFT_NIFTY_TOKEN, from_dt, to_dt,
            interval="5minute", continuous=False, oi=False,
        )
    except Exception as exc:
        print(f"  [WARN] Kite fetch failed: {exc}")
        return []


def _day_window(first_day: date, last_day: date) -> tuple[datetime, datetime]:
    """Request window covering whole days: first_day 00:00 to the midnight after last_day.

    Kite returns nothing (or only the 00:00-02:40 early session) for the most recent
    NSEIX day when the request is a narrow same-day window or ends at 23:59 of that day.
    Ending at the next midnight returns the full day, so every fetch uses whole days and
    picks the needed candle by its timestamp.
    """
    return (datetime.combine(first_day, dtime(0, 0)),
            datetime.combine(last_day + timedelta(days=1), dtime(0, 0)))


def _fetch_candle(
    kc: KiteClient,
    trade_date: date,
    target_time: dtime,
    attempts: int = RETRY_ATTEMPTS,
    wait_seconds: float = RETRY_WAIT_SECONDS,
    sleep=time.sleep,
) -> dict | None:
    """Fetch the trade_date candle starting at target_time, retrying while it is not published yet."""
    for attempt in range(1, attempts + 1):
        candle = _candle_at(_fetch_candles(kc, *_day_window(trade_date, trade_date)), target_time, trade_date)
        if candle:
            return candle
        if attempt < attempts:
            print(f"  [WAIT] {target_time} candle for {trade_date} not available yet "
                  f"(attempt {attempt}/{attempts}); retrying in {wait_seconds:.0f}s")
            sleep(wait_seconds)
    return None


# ── live modes ────────────────────────────────────────────────────────────────

def run_pre_open(db: SupabaseDatabaseClient, kc: KiteClient, trade_date: date) -> dict:
    """Fetch the 9:05 AM candle and save gift_0910 (its close, i.e. price at 9:10)."""
    now = datetime.now(IST).replace(tzinfo=None)
    if now.date() == trade_date and now.time() < PRE_OPEN_READY_TIME:
        print(f"  [WARN] 9:05 candle is not complete before {PRE_OPEN_READY_TIME}; not saving gift_0910.")
        return {"mode": "pre-open", "trade_date": str(trade_date), "status": "too_early"}
    candle = _fetch_candle(kc, trade_date, PRE_OPEN_CANDLE_TIME)
    if not candle:
        print(f"  [WARN] GIFT NIFTY 9:05 candle not found for {trade_date}")
        return {"mode": "pre-open", "trade_date": str(trade_date), "status": "missing"}
    db.upsert_gift_nifty_0910([(trade_date, float(candle["close"]), now)])
    print(f"  gift_0910 saved for {trade_date}: close={candle['close']}")
    return {"mode": "pre-open", "trade_date": str(trade_date),
            "status": "ok", "gift_0910": float(candle["close"]),
            "gift_0855": save_gift_0855(db, kc, trade_date)}


def save_gift_0855(db: SupabaseDatabaseClient, kc: KiteClient, trade_date: date) -> float | None:
    """Save gift_0855 = close of the 08:50 candle, the same rule as the 1530/0855 backfill.

    The big-day flag uses the 08:55 -> 09:10 GIFT move. A failure here is reported but never
    stops the gift_0910 capture, which the morning pipeline needs first.
    """
    try:
        candle = _candle_at(_fetch_candles(kc, *_day_window(trade_date, trade_date)), PRE_0855_CANDLE_TIME, trade_date)
        if not candle:
            print(f"  [WARN] GIFT NIFTY 08:50 candle not found for {trade_date}; gift_0855 not saved.")
            return None
        db.upsert_gift_nifty_0855([(trade_date, float(candle["close"]))])
        print(f"  gift_0855 saved for {trade_date}: close={candle['close']}")
        return float(candle["close"])
    except Exception as exc:  # noqa: BLE001 - optional input; gift_0910 is already saved
        print(f"  [WARN] gift_0855 not saved for {trade_date}: {exc}")
        return None


def run_open(db: SupabaseDatabaseClient, kc: KiteClient, trade_date: date) -> dict:
    """Fetch 9:15 AM candle and save gift_920 (close_920) for trade_date."""
    now = datetime.now(IST).replace(tzinfo=None)
    candle = _fetch_candle(kc, trade_date, OPEN_CANDLE_TIME)
    if not candle:
        print(f"  [WARN] GIFT NIFTY 9:15 candle not found for {trade_date}")
        return {"mode": "open", "trade_date": str(trade_date), "status": "missing"}
    db.upsert_gift_nifty_snapshots([(
        trade_date,
        float(candle["open"]), float(candle["high"]),
        float(candle["low"]),  float(candle["close"]),
        now,
    )])
    print(f"  gift_920 saved for {trade_date}: close={candle['close']}")
    return {"mode": "open", "trade_date": str(trade_date),
            "status": "ok", "gift_920": float(candle["close"])}


def run_close(
    db: SupabaseDatabaseClient,
    kc: KiteClient,
    trade_date: date,
    attempts: int = RETRY_ATTEMPTS,
    retry_seconds: float = RETRY_WAIT_SECONDS,
    sleep=time.sleep,
) -> dict:
    """Fetch the 3:10 PM candle and save gift_1515 for trade_date, retrying while it is not published."""
    candle = _fetch_candle(kc, trade_date, CLOSE_CANDLE_TIME, attempts, retry_seconds, sleep)
    if not candle:
        print(f"  [WARN] GIFT NIFTY 3:10 PM candle not found for {trade_date} after {attempts} attempts")
        return {"mode": "close", "trade_date": str(trade_date), "status": "missing"}
    now = datetime.now(IST).replace(tzinfo=None)
    db.upsert_gift_nifty_1515([(trade_date, float(candle["close"]), now)])
    print(f"  gift_1515 saved for {trade_date}: close={candle['close']}")
    return {"mode": "close", "trade_date": str(trade_date),
            "status": "ok", "gift_1515": float(candle["close"])}


def _sessions_missing_gift_1515(db: SupabaseDatabaseClient, start: date, end: date) -> list[date]:
    """NSE sessions in [start, end] with no stored gift_1515."""
    with db.conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.calendar_date FROM "TradingCalendar" c
            LEFT JOIN "GiftNiftySnapshot" g ON g.trade_date = c.calendar_date
            WHERE c.exchange = 'NSE' AND c.is_trading_day AND c.calendar_date BETWEEN %s AND %s
              AND g.gift_1515 IS NULL
            ORDER BY c.calendar_date
            """,
            (start, end),
        )
        return [row[0] for row in cur.fetchall()]


def repair_missing_gift_1515(db: SupabaseDatabaseClient, kc: KiteClient, today: date,
                             lookback_days: int = CLOSE_REPAIR_LOOKBACK_DAYS) -> dict:
    """Fill gift_1515 for recent past sessions where the close job missed it (history is complete by then)."""
    missing = _sessions_missing_gift_1515(db, today - timedelta(days=lookback_days), today - timedelta(days=1))
    repaired: list[str] = []
    for day in missing:
        candle = _fetch_candle(kc, day, CLOSE_CANDLE_TIME, attempts=1)
        if candle:
            db.upsert_gift_nifty_1515([(day, float(candle["close"]), datetime.now(IST).replace(tzinfo=None))])
            repaired.append(str(day))
    if missing:
        print(f"  gift_1515 repair: missing {[str(d) for d in missing]}, repaired {repaired}")
    return {"missing": [str(d) for d in missing], "repaired": repaired}


# ── backfill mode ─────────────────────────────────────────────────────────────

def run_backfill(
    db: SupabaseDatabaseClient,
    kc: KiteClient,
    start_date: date,
    end_date: date,
) -> dict:
    """Fetch full 5m candle history, extract both snapshots, upsert all rows."""
    now = datetime.now(IST).replace(tzinfo=None)
    full_rows: list[tuple] = []
    pre_open_rows: list[tuple] = []
    cur = start_date
    total_fetched = 0

    print(f"Backfill: GIFT NIFTY snapshots {start_date} to {end_date} ...")
    while cur <= end_date:
        chunk_end = min(cur + timedelta(days=CHUNK_DAYS - 1), end_date)
        print(f"  Chunk: {cur} to {chunk_end}")
        candles = _fetch_candles(kc, *_day_window(cur, chunk_end))
        total_fetched += len(candles)

        # Index candles by (date, time)
        by_dt: dict[tuple, dict] = {}
        for c in candles:
            ct = c["date"]
            if hasattr(ct, "tzinfo") and ct.tzinfo:
                ct = ct.astimezone(IST).replace(tzinfo=None)
            by_dt[(ct.date(), ct.time())] = c

        # Collect rows for dates in this chunk that have at least one snapshot
        d = cur
        while d <= chunk_end:
            c_open  = by_dt.get((d, OPEN_CANDLE_TIME))
            c_close = by_dt.get((d, CLOSE_CANDLE_TIME))
            c_pre   = by_dt.get((d, PRE_OPEN_CANDLE_TIME))
            if c_pre:
                pre_open_rows.append((d, float(c_pre["close"]), now))
            if c_open or c_close:
                full_rows.append((
                    d,
                    float(c_open["open"])  if c_open  else None,
                    float(c_open["high"])  if c_open  else None,
                    float(c_open["low"])   if c_open  else None,
                    float(c_open["close"]) if c_open  else None,
                    float(c_close["close"]) if c_close else None,
                    now,
                ))
            d += timedelta(days=1)
        cur = chunk_end + timedelta(days=1)

    print(f"Fetched {total_fetched} raw candles; {len(full_rows)} dates have an open/close "
          f"snapshot and {len(pre_open_rows)} have a 9:10 snapshot.")
    if full_rows:
        upserted = db.upsert_gift_nifty_full(full_rows)
        print(f"Upserted {upserted} rows into GiftNiftySnapshot.")
    if pre_open_rows:
        upserted_pre = db.upsert_gift_nifty_0910(pre_open_rows)
        print(f"Upserted {upserted_pre} gift_0910 values into GiftNiftySnapshot.")
    return {
        "mode": "backfill", "start": str(start_date), "end": str(end_date),
        "rows": len(full_rows), "gift_0910_rows": len(pre_open_rows),
        "gift_1515_rows": sum(1 for r in full_rows if r[5] is not None),
    }


# ── entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Capture GIFT NIFTY 5m snapshots (gift_0910, gift_920 and/or gift_1515)."
    )
    parser.add_argument("--underlying", default="NIFTY",
                        help="Underlying symbol (reserved for future multi-underlying support).")
    parser.add_argument("--mode", choices=["pre-open", "open", "close", "backfill"], required=True,
                        help="pre-open=9:11 AM (gift_0910), open=9:20 AM (gift_920), "
                             "close=3:15 PM (gift_1515), backfill=all three.")
    parser.add_argument("--start", default="2024-01-01",
                        help="Backfill start date (default: 2024-01-01).")
    parser.add_argument("--end", default=None,
                        help="Backfill end date (default: today).")
    args = parser.parse_args()

    if args.mode != "backfill" and skip_if_weekend(f"GIFT {args.mode}"):
        return

    settings = get_settings()
    db = SupabaseDatabaseClient(settings)
    db.connect()

    # Apply migrations 033 and 048 (idempotent)
    migrations_dir = SERVICE_ROOT / "data_manager" / "db" / "migrations"
    for mig_name in ("033_add_gift_nifty_1515.sql", "048_add_gift_nifty_0910.sql"):
        with db.conn.cursor() as cur:
            cur.execute((migrations_dir / mig_name).read_text(encoding="utf-8"))
    db.conn.commit()

    try:
        kc = KiteClient(settings)
        kc.authenticate()

        if args.mode == "pre-open":
            result = run_pre_open(db, kc, date.today())
            try:
                result["gift_1515_repair"] = repair_missing_gift_1515(db, kc, date.today())
            except Exception as exc:  # noqa: BLE001 - the repair must never block the pre-open capture
                print(f"  [WARN] gift_1515 repair failed: {exc}")
        elif args.mode == "open":
            result = run_open(db, kc, date.today())
        elif args.mode == "close":
            result = run_close(db, kc, date.today())
        else:
            start = date.fromisoformat(args.start)
            end   = date.fromisoformat(args.end) if args.end else date.today()
            result = run_backfill(db, kc, start, end)
    finally:
        db.close()

    print(result)
    if args.mode == "close" and result.get("status") != "ok":
        sys.exit(2)  # mark the scheduled job FAILED instead of a silent success


if __name__ == "__main__":
    main()
