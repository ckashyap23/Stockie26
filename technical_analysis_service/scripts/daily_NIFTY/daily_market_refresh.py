"""
Daily NIFTY/index underlying OHLC refresh.

This is the morning/manual entrypoint for:
  - UnderlyingSnapshot daily OHLC rows
  - SignalFeatureDaily rows via scripts/Common/calculate_underlying_features.py
  - NIFTY futures volume from the NSE FO bhavcopy via
    scripts/backfill_NIFTY/backfill_nifty_volume.py (Kite returns 0 index volume)
  - India VIX into MacroFactorDaily via
    scripts/backfill_NIFTY/backfill_india_vix.py (volatility input)

Default date behavior:
  - Morning/pre-close run: refresh yesterday.
  - After market close: refresh today.
  - --lookback N extends the start date backward N calendar days from the target.

Usage:
    python scripts/daily_NIFTY/daily_market_refresh.py
    python scripts/daily_NIFTY/daily_market_refresh.py --underlying NIFTY
    python scripts/daily_NIFTY/daily_market_refresh.py --underlying ALL
"""

from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, output_dir as service_output_dir, load_environment, child_environment

import argparse
import sys
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import pytz
from dotenv import load_dotenv

project_root = SERVICE_ROOT

from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.client_factory import get_database_client
from technical_analysis_service.data_manager.kite_client import KiteClient
from technical_analysis_service.scripts.Common.schedule_guard import skip_if_weekend


IST = pytz.timezone("Asia/Kolkata")
MARKET_CLOSE_IST = dtime(15, 35)
# NSE publishes session D's F&O bhavcopy in the evening, after this refresh runs, so the PCR and
# futures-OI steps re-fetch a trailing window: a file missed on D is picked up on a later run.
NSE_BHAVCOPY_LOOKBACK_DAYS = 7
# 5-minute candle window: 9:15 through the 15:25 bar (the last full candle,
# closing at 15:30) -- 75 bars a session, matching backfill_underlying.py.
CANDLE_FIRST = dtime(9, 15)
CANDLE_LAST = dtime(15, 25)
CANDLE_COMPANIONS = ("BANKNIFTY",)


def _default_end_date() -> date:
    now_ist = datetime.now(IST)
    if now_ist.time() >= MARKET_CLOSE_IST:
        return now_ist.date()
    return now_ist.date() - timedelta(days=1)


def _resolve_date_range(
    start_raw: str | None,
    end_raw: str | None,
    lookback: int,
) -> tuple[date, date]:
    if lookback < 1:
        raise ValueError("--lookback must be >= 1")

    if start_raw or end_raw:
        if not start_raw or not end_raw:
            raise ValueError("--start and --end must be provided together")
        start_date = date.fromisoformat(start_raw)
        end_date = date.fromisoformat(end_raw)
    else:
        end_date = _default_end_date()
        start_date = end_date - timedelta(days=lookback - 1)

    if start_date > end_date:
        raise ValueError("start date must be <= end date")
    return start_date, end_date


def _nse_window_start(start_date: date, end_date: date) -> date:
    """Start of the bhavcopy window: at least NSE_BHAVCOPY_LOOKBACK_DAYS calendar days ending on end_date."""
    return min(start_date, end_date - timedelta(days=NSE_BHAVCOPY_LOOKBACK_DAYS - 1))


def run_daily_market_refresh(
    start_date: date,
    end_date: date,
    underlyings: list[str] | None = None,
) -> dict:
    settings = get_settings()
    if not (settings.database_provider == "supabase" or settings.supabase_conn_str):
        raise RuntimeError("daily_market_refresh.py now supports the Supabase NIFTY pipeline only.")
    return run_supabase_daily_market_refresh(start_date, end_date, underlyings)


def run_supabase_daily_market_refresh(
    start_date: date,
    end_date: date,
    underlyings: list[str] | None = None,
) -> dict:
    settings = get_settings()
    kite_client = KiteClient(settings)
    kite_client.authenticate()

    db = get_database_client(settings)
    db.connect()
    try:
        if hasattr(db, "create_core_tables"):
            db.create_core_tables()
        watched = db.get_watched_instruments(instrument_type="INDEX")
        symbols = _resolve_underlyings(watched, underlyings)
        watched_by_symbol = {w.tradingsymbol.upper(): w for w in watched}

        loaded_at = datetime.now(IST).replace(tzinfo=None)
        rows = []
        missing_tokens = []
        for symbol in symbols:
            watched_row = watched_by_symbol.get(symbol)
            if not watched_row or not watched_row.instrument_token:
                missing_tokens.append(symbol)
                continue
            candles = kite_client.kite.historical_data(
                watched_row.instrument_token,
                datetime.combine(start_date, dtime(9, 15)),
                datetime.combine(end_date, dtime(15, 30)),
                interval="day",
                continuous=False,
                oi=False,
            )
            for c in candles:
                c_dt = c["date"].replace(tzinfo=None)
                rows.append((
                    symbol,
                    c_dt.date(),
                    loaded_at,
                    float(c["open"]) if c.get("open") is not None else None,
                    float(c["high"]) if c.get("high") is not None else None,
                    float(c["low"]) if c.get("low") is not None else None,
                    float(c["close"]) if c.get("close") is not None else None,
                    int(c["volume"]) if c.get("volume") is not None else None,
                ))
        if missing_tokens:
            raise RuntimeError(
                "Missing active WatchedInstrument instrument_token for: "
                + ", ".join(missing_tokens)
            )
        summary = db.upsert_underlying_snapshots(rows)

        # ── 5-minute candles for the underlying (UnderlyingCandle5m) ──────────
        # BANKNIFTY candles are research/backtest inputs alongside NIFTY, so
        # they ride along with a NIFTY refresh (as the breadth step below does
        # for BANKNIFTY daily closes) without adding BANKNIFTY features.
        candle_symbols = list(symbols)
        if "NIFTY" in candle_symbols:
            candle_symbols += [s for s in CANDLE_COMPANIONS if s not in candle_symbols]
        rows_5m: list[tuple] = []
        for symbol in candle_symbols:
            watched_row = watched_by_symbol.get(symbol)
            if not watched_row or not watched_row.instrument_token:
                print(f"[WARN] No active WatchedInstrument token for {symbol}; 5-min candles skipped")
                continue
            try:
                candles_5m = kite_client.kite.historical_data(
                    watched_row.instrument_token,
                    datetime.combine(start_date, dtime(9, 15)),
                    datetime.combine(end_date, dtime(15, 30)),
                    interval="5minute",
                    continuous=False,
                    oi=False,
                )
            except Exception as exc:
                print(f"[WARN] 5-min fetch failed for {symbol}: {exc}")
                continue
            for c in candles_5m:
                c_dt = c["date"].replace(tzinfo=None)
                if c_dt.time() < CANDLE_FIRST or c_dt.time() > CANDLE_LAST:
                    continue
                rows_5m.append((
                    symbol,
                    c_dt.date(),
                    c_dt,
                    float(c["open"]),
                    float(c["high"]),
                    float(c["low"]),
                    float(c["close"]),
                    int(c["volume"]) if c.get("volume") is not None else None,
                ))
        summary_5m = db.upsert_underlying_candles_5m(rows_5m)
        print(f"  5-min underlying candles upserted: {summary_5m.get('inserted', len(rows_5m))}")
    finally:
        db.close()

    # Breadth (advance/decline, new-high ratio) and BANKNIFTY relative strength are
    # derived from NIFTY50 constituent and BANKNIFTY daily closes. Refresh them
    # before the features run, otherwise those columns silently go NULL.
    # Resilient like the other side loads: a failure here must not fail the refresh.
    breadth_inputs_summary: dict = {}
    if "NIFTY" in symbols:
        from technical_analysis_service.scripts.backfill_NIFTY.backfill_underlying import run_backfill_underlying_data
        for instrument_type, names in (("NIFTY50", ["ALL"]), ("INDEX", ["BANKNIFTY"])):
            try:
                run_backfill_underlying_data(
                    instrument_type=instrument_type,
                    start_date=start_date,
                    end_date=end_date,
                    underlyings=names,
                    include_daily=True,
                    include_candles=False,
                )
                breadth_inputs_summary[instrument_type] = "ok"
            except Exception as exc:  # noqa: BLE001 - resilience for the cron job
                print(f"[WARN] {instrument_type} daily refresh for breadth skipped: {exc}")
                breadth_inputs_summary[instrument_type] = {"error": str(exc)}

    from technical_analysis_service.scripts.Common.calculate_underlying_features import run_calculate_underlying_features
    feature_summary = run_calculate_underlying_features(
        start_date=start_date,
        end_date=end_date,
        underlyings=symbols,
    )

    # Kite returns 0 volume for index OHLC, so backfill NIFTY futures volume from
    # the NSE FO bhavcopy and recompute the rolling volume windows. This is an
    # external HTTP call; never let an NSE outage fail the daily refresh.
    volume_summary: dict | None = None
    if "NIFTY" in symbols:
        try:
            from technical_analysis_service.scripts.backfill_NIFTY.backfill_nifty_volume import run_volume_backfill
            volume_summary = run_volume_backfill(start_date, end_date)
        except Exception as exc:  # noqa: BLE001 - resilience for the cron job
            print(f"[WARN] NIFTY volume backfill skipped: {exc}")
            volume_summary = {"error": str(exc)}

    # India VIX is the volatility input but is not part of the index OHLC
    # candles, so fetch it from Kite into MacroFactorDaily. Resilient like the
    # volume step: a Kite/VIX hiccup must not fail the daily refresh.
    pcr_summary: dict | None = None
    if "NIFTY" in symbols:
        try:
            from technical_analysis_service.scripts.backfill_NIFTY.backfill_nifty_option_pcr import run_backfill_nifty_option_pcr
            pcr_summary = run_backfill_nifty_option_pcr(_nse_window_start(start_date, end_date), end_date)
        except Exception as exc:  # noqa: BLE001 - resilience for the cron job
            print(f"[WARN] NIFTY option PCR backfill skipped: {exc}")
            pcr_summary = {"error": str(exc)}

    # India VIX is the volatility input but is not part of the index OHLC
    # candles, so fetch it from Kite into MacroFactorDaily. Resilient like the
    # volume step: a Kite/VIX hiccup must not fail the daily refresh.
    oi_regime_summary: dict | None = None
    if "NIFTY" in symbols:
        try:
            from technical_analysis_service.scripts.backfill_NIFTY.backfill_nifty_oi_regime import run_backfill_nifty_oi_regime
            oi_regime_summary = run_backfill_nifty_oi_regime(_nse_window_start(start_date, end_date), end_date)
        except Exception as exc:  # noqa: BLE001 - resilience for the cron job
            print(f"[WARN] NIFTY oi_regime backfill skipped: {exc}")
            oi_regime_summary = {"error": str(exc)}

    # India VIX is the volatility input but is not part of the index OHLC
    # candles, so fetch it from Kite into MacroFactorDaily. Resilient like the
    # volume step: a Kite/VIX hiccup must not fail the daily refresh.
    vix_summary: dict | None = None
    try:
        from technical_analysis_service.scripts.backfill_NIFTY.backfill_india_vix import run_backfill_india_vix
        vix_summary = run_backfill_india_vix(start_date, end_date)
    except Exception as exc:  # noqa: BLE001 - resilience for the cron job
        print(f"[WARN] India VIX backfill skipped: {exc}")
        vix_summary = {"error": str(exc)}

    return {
        "provider": "supabase",
        "underlyings": symbols,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "underlying_snapshot": summary,
        "breadth_inputs": breadth_inputs_summary,
        "signal_features": feature_summary,
        "nifty_volume": volume_summary,
        "nifty_option_pcr": pcr_summary,
        "nifty_oi_regime": oi_regime_summary,
        "india_vix": vix_summary,
    }


def _resolve_underlyings(watched: list, underlyings: list[str] | None) -> list[str]:
    if not underlyings:
        return ["NIFTY"]
    requested = [u.strip().upper() for u in underlyings if u and u.strip()]
    if "ALL" in requested:
        return [w.tradingsymbol.upper() for w in watched if w.tradingsymbol]
    return requested


def main() -> None:
    load_environment()

    parser = argparse.ArgumentParser(
        description="Refresh daily underlying OHLC rows and chained SignalFeatureDaily rows."
    )
    parser.add_argument("--start", help="Start date YYYY-MM-DD. Must be used with --end.")
    parser.add_argument("--end", help="End date YYYY-MM-DD. Must be used with --start.")
    parser.add_argument(
        "--lookback",
        type=int,
        default=1,
        help="Calendar days to refresh when --start/--end are omitted. Default: 1.",
    )
    parser.add_argument(
        "--underlying",
        action="append",
        dest="underlyings",
        help="Underlying symbol. Default: NIFTY. Use ALL for every active INDEX in WatchedInstrument.",
    )
    args = parser.parse_args()

    if not args.start and not args.end and skip_if_weekend("Market refresh"):
        return

    start_date, end_date = _resolve_date_range(args.start, args.end, args.lookback)
    symbols = [s.strip().upper() for s in args.underlyings] if args.underlyings else None

    print(f"Daily market refresh: {start_date} to {end_date}")
    print(f"Underlyings: {symbols or 'all active WatchedInstrument rows'}")

    result = run_daily_market_refresh(
        start_date=start_date,
        end_date=end_date,
        underlyings=symbols,
    )

    print("\nRefresh complete.")
    print(result)

    # ── Chain: re-run prediction pipeline so actual_trade_label is graded ──────
    # Use a 5-calendar-day lookback so at least 2 prior trading days are
    # re-graded (covers the newly-arrived today OHLC resolving yesterday's label).
    import subprocess
    pred_start = (end_date - timedelta(days=5)).isoformat()
    pred_end   = end_date.isoformat()
    print(f"\n-- Chaining prediction pipeline {pred_start} -> {pred_end} --")
    pred_proc = subprocess.run(
        [sys.executable,
         "-m", "technical_analysis_service.scripts.daily_NIFTY.daily_nifty_prediction",
         "--start", pred_start, "--end", pred_end],
        capture_output=True, text=True, cwd=str(service_output_dir()),
        env=child_environment(),
    )
    print((pred_proc.stdout or "").strip()[-3000:])
    if pred_proc.returncode != 0:
        print(f"[WARN] Prediction pipeline exited {pred_proc.returncode}:\n"
              f"{(pred_proc.stderr or '').strip()[-800:]}")
    else:
        print("Prediction pipeline complete.")


if __name__ == "__main__":
    main()
