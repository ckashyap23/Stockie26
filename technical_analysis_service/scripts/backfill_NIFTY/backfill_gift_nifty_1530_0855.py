"""Backfill GiftNiftySnapshot.gift_1530 / gift_0855 from Kite 5-minute GIFT NIFTY candles.

One rule for every date (NIFTY trading days from UnderlyingSnapshot):
  gift_1530(D) = close of the 15:25 IST candle on D
  gift_0855(D) = close of the 08:50 IST candle on D
A missing candle leaves the value NULL; nothing is filled or carried forward.
Re-runnable: only these two columns are written, other columns are untouched.

Usage:
    python -m technical_analysis_service.scripts.backfill_NIFTY.backfill_gift_nifty_1530_0855
    python -m technical_analysis_service.scripts.backfill_NIFTY.backfill_gift_nifty_1530_0855 --start 2023-11-20 --end 2026-12-08
"""
from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, load_environment

import argparse
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

load_environment()

from technical_analysis_service.common.config import get_settings  # noqa: E402
from technical_analysis_service.data_manager.db.supabase_client import SupabaseDatabaseClient  # noqa: E402
from technical_analysis_service.data_manager.kite_client import KiteClient  # noqa: E402

GIFT_NIFTY_TOKEN = 291849
IST = ZoneInfo("Asia/Kolkata")
KITE_5M_FIRST_DATE = date(2023, 11, 20)
CHUNK_DAYS = 60
SLOTS = {dtime(15, 25): "gift_1530", dtime(8, 50): "gift_0855"}
MIGRATION = SERVICE_ROOT / "data_manager" / "db" / "migrations" / "050_add_gift_nifty_1530_0855.sql"


def extract_slots(candles: list[dict], trading_days: set[date]) -> dict[date, dict[str, float]]:
    """Map trading day -> {column: candle close} for the 15:25 and 08:50 candles."""
    out: dict[date, dict[str, float]] = {}
    for c in candles:
        ts = c["date"]
        if getattr(ts, "tzinfo", None) is not None:
            ts = ts.astimezone(IST).replace(tzinfo=None)
        column = SLOTS.get(ts.time())
        if column and ts.date() in trading_days:
            out.setdefault(ts.date(), {})[column] = float(c["close"])
    return out


def run(start: date, end: date) -> dict:
    start = max(start, KITE_5M_FIRST_DATE)
    settings = get_settings()
    db = SupabaseDatabaseClient(settings)
    db.connect()
    with db.conn.cursor() as cur:
        cur.execute(MIGRATION.read_text(encoding="utf-8"))
        cur.execute(
            'SELECT trade_date FROM "UnderlyingSnapshot" WHERE underlying = %s AND trade_date BETWEEN %s AND %s',
            ("NIFTY", start, end),
        )
        trading_days = {r[0] for r in cur.fetchall()}
    db.conn.commit()

    kc = KiteClient(settings)
    kc.authenticate()
    values: dict[date, dict[str, float]] = {}
    cur_day = start
    while cur_day <= end:
        chunk_end = min(cur_day + timedelta(days=CHUNK_DAYS - 1), end)
        candles = kc.kite.historical_data(
            GIFT_NIFTY_TOKEN,
            datetime.combine(cur_day, dtime(0, 0)),
            # End at the next midnight: Kite drops the latest day's main GIFT session when the
            # request ends at 23:59 of that day. extract_slots keeps only the target trading days.
            datetime.combine(chunk_end + timedelta(days=1), dtime(0, 0)),
            interval="5minute", continuous=False, oi=False,
        )
        values.update(extract_slots(candles, trading_days))
        print(f"  {cur_day} to {chunk_end}: {len(candles)} candles")
        cur_day = chunk_end + timedelta(days=1)

    now = datetime.now(IST).replace(tzinfo=None)
    rows = [(d, v.get("gift_1530"), v.get("gift_0855"), now) for d, v in sorted(values.items())]
    from psycopg2.extras import execute_values
    with db.conn.cursor() as cur:
        execute_values(
            cur,
            """
            INSERT INTO "GiftNiftySnapshot" (trade_date, gift_1530, gift_0855, fetched_at)
            VALUES %s
            ON CONFLICT (trade_date) DO UPDATE SET
                gift_1530 = EXCLUDED.gift_1530,
                gift_0855 = EXCLUDED.gift_0855
            """,
            rows,
        )
    db.conn.commit()
    db.close()

    missing_1530 = sorted(d for d in trading_days if values.get(d, {}).get("gift_1530") is None)
    missing_0855 = sorted(d for d in trading_days if values.get(d, {}).get("gift_0855") is None)
    summary = {
        "start": start.isoformat(), "end": end.isoformat(), "trading_days": len(trading_days),
        "rows_written": len(rows),
        "missing_gift_1530": [d.isoformat() for d in missing_1530],
        "missing_gift_0855": [d.isoformat() for d in missing_0855],
    }
    print(summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--start", default=KITE_5M_FIRST_DATE.isoformat())
    parser.add_argument("--end", default=None)
    args = parser.parse_args()
    run(date.fromisoformat(args.start), date.fromisoformat(args.end) if args.end else date.today())


if __name__ == "__main__":
    main()
