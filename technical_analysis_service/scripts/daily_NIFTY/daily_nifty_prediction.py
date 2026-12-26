"""
Daily NIFTY final-prediction job.

This is the PRODUCTION daily entrypoint that predicts the next trading day (n+1)
and persists the result. It is prediction-only: it assumes the upstream daily
market refresh has already run for the day, i.e. "SignalFeatureDaily" (prices +
features), the NIFTY futures volume and India VIX in "MacroFactorDaily" are
up to date. Run scripts/daily_NIFTY/daily_market_refresh.py first.

What it does
------------
  1. Runs the shared precision cascade via
     technical_analysis_service.analysis.cascade.pipeline.generate_prediction_csv, which drives
     the shared cascade engine (src/technical_analysis/cascade) with the PROMOTED
     strategy roster. This writes:
       - output/backtest/NIFTY/production/NIFTY_prediction.csv
       - output/backtest/NIFTY/production/NIFTY_prediction_summary.txt
     The latest unresolved day (n+1) is predicted; its actual_trade_label stays
     blank until the outcome lands on a later run.
  2. Upserts into the Supabase "NiftyPrediction" table only the rows that change: the new day,
     plus any stored row still waiting for its outcome (normally yesterday's), looking back at most
     REFRESH_LOOKBACK_DAYS. Past rows keep what was predicted at the time. The cascade itself still
     runs over the full history, and the CSV keeps every row.
     Backfill is separate and explicit: pass --start/--end to rewrite that range (e.g. after a
     strategy rule changes).
  3. Scores the 09:20 big-day flag for the latest row's trade day and stores it in
     "BigDayFlag" (analysis/bigday/flag.py). The prediction is not changed by it;
     paper entry reads both. A flag failure is reported and never fails the job.

Why both CSV and DB: Render's filesystem is ephemeral, so the DB is the durable
record (and lets yesterday's pending row get its actual_trade_label filled in on
the next run); the CSV/summary are kept for the local dashboard.

Usage:
    python scripts/daily_NIFTY/daily_nifty_prediction.py                    # daily: new + pending rows
    python scripts/daily_NIFTY/daily_nifty_prediction.py --model-version cascade_v1
    python -m technical_analysis_service.scripts.daily_NIFTY.daily_nifty_prediction \
        --start 2024-01-01 --end 2026-12-31                                 # backfill a range
"""

from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, load_environment

import argparse
import os
import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

project_root = SERVICE_ROOT
load_environment()

from technical_analysis_service.analysis.cascade.pipeline import DEFAULT_OUTPUT, generate_prediction_csv
from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.client_factory import get_database_client
from technical_analysis_service.scripts.Common.schedule_guard import skip_if_weekend

# The daily run rewrites at most this far back from the latest stored signal day, so one row that can
# never be graded (e.g. missing candles) cannot drag the daily write back into history.
REFRESH_LOOKBACK_DAYS = 14

# Columns persisted to "NiftyPrediction" (everything the cascade CSV exposes).
_DB_COLS = [
    "signal_date", "next_trade_date",
    "open_915", "high_day", "low_day", "close_1515", "volume_day",
    "vix_close", "vix_chg_1d", "vix_chg_pct",
    "next_open", "next_high", "next_low", "next_close", "next_return_pct",
    "final_prediction", "effective_prediction",
    "direction", "primary_strategy", "primary_strategy_type",
    "strategy_precision", "signal_style", "strength_score", "strength_label",
    "confidence_level", "actual_trade_label", "actual_trade_label_relaxed",
    "bull_score", "bear_score", "signal_quality", "actual_quality_label",
    "quality_horizon_days",
    "global_risk_off",
    "global_gate_reason",
    "global_us_return_mean",
    "global_europe_return_mean",
    "global_asia_partial_return_mean",
    "global_asia_overnight_return_mean",
    "event_gate_reason", "gap_gate_reason",
]


def _frame_to_rows(df: pd.DataFrame, symbol: str, model_version: str) -> list[dict]:
    """Convert the prediction frame to upsert dicts, mapping NaN/NaT -> None so
    pending (n+1) rows store NULL outcomes.

    next_trade_date is now filled from TradingCalendar in dataset.py, so NaT only
    occurs when the calendar table is not populated far enough ahead. Such rows are
    skipped here as the execution date is genuinely unknown.
    """
    sub = df.reindex(columns=_DB_COLS)
    sub = sub.astype(object).where(pd.notna(sub), None)
    # Skip rows with no next_trade_date — calendar not populated far enough
    sub = sub[sub["next_trade_date"].notna()]
    rows: list[dict] = []
    for rec in sub.to_dict("records"):
        rec["symbol"] = symbol.upper()
        rec["model_version"] = model_version
        # global_risk_off is stored as 0.0/1.0 float in the frame; cast to Python bool
        if rec.get("global_risk_off") is not None:
            rec["global_risk_off"] = bool(rec["global_risk_off"])
        rows.append(rec)
    return rows


def _record_bigday_flag(db, latest: pd.Series, underlying: str) -> dict | None:
    """Store the big-day flag for the latest prediction's trade day; never fails the prediction job.

    Run before 09:20 (or in the evening for the next day) the 09:15 candle is not there yet, so the row
    is MISSING_INPUTS; the 09:24 run on the trade day overwrites it with the scored flag.
    """
    try:
        from technical_analysis_service.analysis.bigday.flag import record_bigday_flag
        trade_date, signal_date = pd.to_datetime(latest.get("next_trade_date")), pd.to_datetime(latest["signal_date"])
        if pd.isna(trade_date):
            return None
        vix = pd.to_numeric(latest.get("vix_close"), errors="coerce")
        row = record_bigday_flag(db, trade_date.date(), signal_date.date(),
                                 None if pd.isna(vix) else float(vix), underlying.upper())
        print(f"  big-day flag for {row['trade_date']}: status={row['status']} flagged={row['flagged']} "
              f"score={row['score'] if row['score'] is None else round(row['score'], 4)} "
              f"threshold={round(row['threshold'], 4)}"
              + (f" missing={row['missing_inputs']}" if row["missing_inputs"] else ""))
        return {k: row[k] for k in ("trade_date", "status", "flagged", "score")}
    except Exception as exc:  # noqa: BLE001 - the flag is optional; the prediction must still be written
        try:
            db.conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        print(f"  [WARN] big-day flag not recorded: {exc}")
        return None


def refresh_start(pending_min, stored_max, lookback_days: int = REFRESH_LOOKBACK_DAYS):
    """First signal_date the daily run writes, from the stored table's state; None = write all.

    pending_min: earliest stored signal_date still missing its outcome (None if none).
    stored_max: latest stored signal_date (None if the table is empty).
    """
    if stored_max is None:
        return None                                   # empty table: first run writes everything
    stored_max = pd.Timestamp(stored_max)
    floor = stored_max - pd.Timedelta(days=lookback_days)
    if pending_min is not None:
        return max(pd.Timestamp(pending_min), floor)
    return stored_max + pd.Timedelta(days=1)          # nothing pending: only new days


def rows_to_refresh(df: pd.DataFrame, start) -> pd.DataFrame:
    if start is None:
        return df
    return df[pd.to_datetime(df["signal_date"]) >= pd.Timestamp(start)]


def _stored_state(db, underlying: str, model_version: str):
    with db.conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s)", ('"NiftyPrediction"',))
        if cur.fetchone()[0] is None:
            return None, None
        cur.execute(
            """SELECT min(signal_date) FILTER (WHERE actual_trade_label IS NULL
                                                OR actual_quality_label IS NULL),
                      max(signal_date)
               FROM "NiftyPrediction" WHERE symbol = %s AND model_version = %s""",
            (underlying, model_version),
        )
        return cur.fetchone()


def run_daily_nifty_prediction(
    underlying: str = "NIFTY",
    output_path: Path = DEFAULT_OUTPUT,
    write_db: bool = True,
    model_version: str = "cascade_v1",
    start: str | None = None,
    end: str | None = None,
) -> dict:
    # 1) cascade → CSV + summary (also returns the prediction frame).
    result = generate_prediction_csv(
        underlying=underlying.upper(),
        output_path=output_path,
        start=start,
        end=end,
    )
    df = result.get("frame")
    if df is None or df.empty:
        print("No prediction rows produced; nothing to persist.")
        return {**{k: v for k, v in result.items() if k != "frame"}, "db_rows": 0}

    latest = df.iloc[-1]
    print(f"  latest prediction: {latest['signal_date']} "
          f"final={latest['final_prediction']} "
          f"effective={latest['effective_prediction']}"
          + (" (pending outcome)" if pd.isna(latest.get("actual_trade_label")) else ""))

    # 2) persist to Supabase (durable record across Render runs).
    db_rows = 0
    bigday_flag = None
    if write_db:
        settings = get_settings()
        if not (settings.database_provider == "supabase" or settings.supabase_conn_str):
            raise RuntimeError(
                "daily_nifty_prediction.py persists to Supabase only; "
                "set the Supabase provider or pass --no-db."
            )
        db = get_database_client(settings)
        db.connect()
        try:
            to_write = df
            if start is None and end is None:
                pending_min, stored_max = _stored_state(db, underlying, model_version)
                first = refresh_start(pending_min, stored_max)
                to_write = rows_to_refresh(df, first)
                print(f"  daily write: {len(to_write)} row(s) from "
                      f"{'the start' if first is None else first.date()} (past rows are kept as stored)")
            rows = _frame_to_rows(to_write, underlying, model_version)
            db_rows = db.upsert_nifty_predictions(rows)
            bigday_flag = _record_bigday_flag(db, latest, underlying)
        finally:
            db.close()
        print(f"Upserted {db_rows} row(s) into NiftyPrediction "
              f"(model_version={model_version}).")

    return {
        "rows": int(result.get("rows", len(df))),
        "graded_rows": int(result.get("graded_rows", 0)),
        "pending_predicted": int(result.get("pending_predicted", 0)),
        "db_rows": db_rows,
        "bigday_flag": bigday_flag,
        "path": str(output_path),
        "summary_path": result.get("summary_path"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Daily NIFTY n+1 prediction via the precision cascade; "
                    "writes CSV/summary and upserts to Supabase NiftyPrediction.")
    parser.add_argument("--underlying", default="NIFTY", help="Underlying symbol. Default: NIFTY")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT),
                        help=f"Output CSV path. Default: {DEFAULT_OUTPUT}")
    parser.add_argument("--model-version", default="cascade_v1",
                        help="Stored with each prediction row. Default: cascade_v1")
    parser.add_argument("--start", default=None, help="Only write/upsert signal_date >= this date (YYYY-MM-DD).")
    parser.add_argument("--end", default=None, help="Only write/upsert signal_date <= this date (YYYY-MM-DD).")
    args = parser.parse_args()

    if not args.start and not args.end and skip_if_weekend("NIFTY prediction"):
        return

    result = run_daily_nifty_prediction(
        underlying=args.underlying.upper(),
        output_path=Path(args.output),
        write_db=True,
        model_version=args.model_version,
        start=args.start,
        end=args.end,
    )
    print(result)


if __name__ == "__main__":
    main()
