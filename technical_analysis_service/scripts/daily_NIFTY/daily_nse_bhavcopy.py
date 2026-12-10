"""Fetch NSE F&O bhavcopy inputs (option PCR, near-month futures OI / oi_regime) before the open.

NSE publishes session D's bhavcopy in the evening, after the 15:47 market refresh, so D's PCR and
futures OI are not available to that run. This job runs before the 09:24 prediction and re-fetches a
trailing window (default 7 calendar days, ending today) so the prediction sees D's values and any
earlier gap is repaired. Both backfills are idempotent; days without a published file are skipped.
"""
from __future__ import annotations

from technical_analysis_service.runtime import load_environment

import argparse
from datetime import date, timedelta
import json
import sys

load_environment()

from technical_analysis_service.scripts.Common.schedule_guard import skip_if_weekend, today_ist

DEFAULT_LOOKBACK_DAYS = 7


def bhavcopy_window(end_date: date, lookback_days: int = DEFAULT_LOOKBACK_DAYS) -> tuple[date, date]:
    """Inclusive calendar window of `lookback_days` days ending on `end_date`."""
    if lookback_days < 1:
        raise ValueError("lookback_days must be >= 1")
    return end_date - timedelta(days=lookback_days - 1), end_date


def run_nse_bhavcopy_refresh(start_date: date, end_date: date) -> dict:
    """Run the PCR and OI-regime backfills; one failing does not stop the other."""
    summary: dict = {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()}
    try:
        from technical_analysis_service.scripts.backfill_NIFTY.backfill_nifty_option_pcr import run_backfill_nifty_option_pcr
        summary["nifty_option_pcr"] = run_backfill_nifty_option_pcr(start_date, end_date)
    except Exception as exc:  # noqa: BLE001 - report and continue with OI
        print(f"[WARN] NIFTY option PCR backfill failed: {exc}")
        summary["nifty_option_pcr"] = {"error": str(exc)}
    try:
        from technical_analysis_service.scripts.backfill_NIFTY.backfill_nifty_oi_regime import run_backfill_nifty_oi_regime
        summary["nifty_oi_regime"] = run_backfill_nifty_oi_regime(start_date, end_date)
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] NIFTY oi_regime backfill failed: {exc}")
        summary["nifty_oi_regime"] = {"error": str(exc)}
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", default=None, help="Last calendar date YYYY-MM-DD. Default: today (IST).")
    parser.add_argument("--lookback", type=int, default=DEFAULT_LOOKBACK_DAYS,
                        help=f"Calendar days to re-fetch, ending on --end. Default: {DEFAULT_LOOKBACK_DAYS}.")
    args = parser.parse_args()
    if not args.end and skip_if_weekend("NSE bhavcopy refresh"):
        return
    start_date, end_date = bhavcopy_window(date.fromisoformat(args.end) if args.end else today_ist(), args.lookback)
    print(f"NSE bhavcopy refresh: {start_date} to {end_date}")
    summary = run_nse_bhavcopy_refresh(start_date, end_date)
    print(json.dumps(summary, indent=2, default=str))
    if all(isinstance(summary[k], dict) and "error" in summary[k] for k in ("nifty_option_pcr", "nifty_oi_regime")):
        sys.exit(1)


if __name__ == "__main__":
    main()
