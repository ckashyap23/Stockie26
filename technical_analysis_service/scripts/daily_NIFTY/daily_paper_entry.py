from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, load_environment

import argparse
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

project_root = SERVICE_ROOT
load_environment()

from technical_analysis_service.scripts.Common.schedule_guard import skip_if_weekend
from technical_analysis_service.execution.paper import enter_due_paper_trades, prepare_paper_signals
from technical_analysis_service.execution.straddle import enter_flagged_straddle


def _default_trade_date() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Market-open script: prepare paper signals from today's option selection, "
            "then immediately enter all PLANNED trades using live Kite quotes. "
            "Run daily_nifty_signal.py before this to populate NiftyOptionSelection."
        )
    )
    parser.add_argument("--trade-date", default=None, help="Paper trade date YYYY-MM-DD. Default: today IST")
    parser.add_argument("--underlying", default="NIFTY", help="Underlying symbol. Default: NIFTY")
    parser.add_argument("--model-version", default="cascade_v1", help="Prediction model version. Default: cascade_v1")
    parser.add_argument("--slippage-pct", type=float, default=0.0, help="Entry slippage as decimal. Default: 0")
    parser.add_argument("--max-stale-seconds", type=int, default=300, help="Reject quotes older than this. Default: 300")
    args = parser.parse_args()

    if not args.trade_date and skip_if_weekend("Paper entry"):
        return

    trade_date = date.fromisoformat(args.trade_date) if args.trade_date else _default_trade_date()
    symbol = args.underlying.upper()
    model_version = args.model_version

    # Step 1 — copy today's option selections into PaperExecutionSignal
    inserted = prepare_paper_signals(
        trade_date=trade_date,
        symbol=symbol,
        model_version=model_version,
    )
    print({
        "step": "prepare",
        "trade_date": trade_date.isoformat(),
        "underlying": symbol,
        "model_version": model_version,
        "signals_inserted": inserted,
    })

    if inserted == 0:
        print("No new signals to insert — attempting entry on any existing PLANNED signals.")

    # Step 2 — enter all PLANNED signals using live Kite quotes
    entry_result = enter_due_paper_trades(
        trade_date=trade_date,
        symbol=symbol,
        model_version=model_version,
        slippage_pct=args.slippage_pct,
        max_stale_seconds=args.max_stale_seconds,
    )
    print({
        "step": "entry",
        "trade_date": trade_date.isoformat(),
        "underlying": symbol,
        "model_version": model_version,
        **entry_result,
    })

    # Step 2b — option-filter variant (paper-only comparison under its own model_version).
    # Runs after the production entry and can never fail the job.
    from technical_analysis_service.analysis.optionselection.variants import variant_model_version

    variant_version = variant_model_version(model_version)
    try:
        variant_inserted = prepare_paper_signals(
            trade_date=trade_date, symbol=symbol, model_version=variant_version, variant_of=model_version,
        )
        variant_entry = enter_due_paper_trades(
            trade_date=trade_date,
            symbol=symbol,
            model_version=variant_version,
            slippage_pct=args.slippage_pct,
            max_stale_seconds=args.max_stale_seconds,
        )
        print({"step": "option_filter_variant", "model_version": variant_version,
               "signals_inserted": variant_inserted, **variant_entry})
    except Exception as exc:  # noqa: BLE001
        print({"step": "option_filter_variant", "model_version": variant_version, "status": "failed", "reason": str(exc)})

    # Step 3 — BigDayStraddle: NO_POSITION prediction + big-day flag set -> buy an ATM straddle.
    # Independent of steps 1-2 (it only trades on days without a directional signal).
    try:
        straddle_result = enter_flagged_straddle(
            trade_date=trade_date,
            symbol=symbol,
            model_version=model_version,
            max_stale_seconds=args.max_stale_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - reported below; the directional entry above already ran
        straddle_result = {"status": "failed", "reason": str(exc)}
    print({"step": "bigday_straddle", "trade_date": trade_date.isoformat(), **straddle_result})
    if straddle_result.get("status") == "failed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
