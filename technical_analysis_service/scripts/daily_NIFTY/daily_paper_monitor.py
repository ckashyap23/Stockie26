from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, load_environment

import argparse
import sys
from datetime import date, datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

project_root = SERVICE_ROOT
load_environment()

from technical_analysis_service.scripts.Common.schedule_guard import skip_if_weekend
from technical_analysis_service.execution.paper import enter_due_paper_trades, monitor_open_paper_trades


def _default_trade_date() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Monitor open Stockie paper trades and close on OCO target or stop."
    )
    parser.add_argument(
        "--trade-date", default=None,
        help="Optional original paper trade date filter. Default: monitor every OPEN position.",
    )
    parser.add_argument("--underlying", default="NIFTY", help="Underlying symbol. Default: NIFTY")
    parser.add_argument("--model-version", default="cascade_v1", help="Prediction model version. Default: cascade_v1")
    parser.add_argument("--slippage-pct", type=float, default=0.0, help="Exit slippage as decimal. Default: 0")
    parser.add_argument("--max-stale-seconds", type=int, default=300, help="Reject quotes older than this. Default: 300")
    parser.add_argument(
        "--force-exit-time",
        default="15:15",
        help="IST time to force-close still-open same-day paper trades. Default: 15:15.",
    )
    parser.add_argument(
        "--no-eod-force-exit",
        action="store_true",
        help="Disable same-day end-of-day force exit.",
    )
    parser.add_argument(
        "--skip-pending-entry",
        action="store_true",
        help="Do not retry today's PLANNED entries (including CALL reclaim watches).",
    )
    args = parser.parse_args()

    if not args.trade_date and skip_if_weekend("Paper monitor"):
        return

    trade_date = date.fromisoformat(args.trade_date) if args.trade_date else None
    pending_entry = None
    if not args.skip_pending_entry:
        pending_entry = enter_due_paper_trades(
            trade_date=trade_date or _default_trade_date(),
            symbol=args.underlying.upper(),
            model_version=args.model_version,
            slippage_pct=0.0,
            max_stale_seconds=args.max_stale_seconds,
        )
    result = monitor_open_paper_trades(
        trade_date=trade_date,
        symbol=args.underlying.upper(),
        model_version=args.model_version,
        slippage_pct=args.slippage_pct,
        max_stale_seconds=args.max_stale_seconds,
        force_eod_exit=not args.no_eod_force_exit,
        force_exit_time=dtime.fromisoformat(args.force_exit_time),
    )
    print({
        "trade_date": trade_date.isoformat() if trade_date else "ALL_OPEN",
        "underlying": args.underlying.upper(),
        "model_version": args.model_version,
        "pending_entry_retry": pending_entry,
        **result,
    })

    # Option-filter variant trades (paper-only, own model_version); never fails the production run.
    from technical_analysis_service.analysis.optionselection.variants import variant_model_version

    variant_version = variant_model_version(args.model_version)
    try:
        variant_pending = None
        if not args.skip_pending_entry:
            variant_pending = enter_due_paper_trades(
                trade_date=trade_date or _default_trade_date(),
                symbol=args.underlying.upper(),
                model_version=variant_version,
                slippage_pct=0.0,
                max_stale_seconds=args.max_stale_seconds,
            )
        variant_result = monitor_open_paper_trades(
            trade_date=trade_date,
            symbol=args.underlying.upper(),
            model_version=variant_version,
            slippage_pct=args.slippage_pct,
            max_stale_seconds=args.max_stale_seconds,
            force_eod_exit=not args.no_eod_force_exit,
            force_exit_time=dtime.fromisoformat(args.force_exit_time),
        )
        print({"model_version": variant_version, "pending_entry_retry": variant_pending, **variant_result})
    except Exception as exc:  # noqa: BLE001
        print({"model_version": variant_version, "status": "failed", "reason": str(exc)})


if __name__ == "__main__":
    main()
