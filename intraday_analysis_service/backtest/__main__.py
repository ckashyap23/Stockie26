"""Run the once-a-day intraday backtest and write trades.csv, days.csv and summary.csv to output/<run>/.

    python -m intraday_analysis_service.backtest --start 2024-01-01 --end 2026-12-31

For short trades with small targets, several a day, see: python -m intraday_analysis_service.backtest.scalp
"""
from __future__ import annotations

import argparse
from datetime import date, datetime

import pandas as pd

from intraday_analysis_service.backtest.dataset import day_row, load_days
from intraday_analysis_service.backtest.report import summary_table
from intraday_analysis_service.backtest.rules import day_trades
from intraday_analysis_service.config import OUTPUT_DIR, BacktestConfig, load_environment


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start", type=date.fromisoformat, default=date(2024, 1, 1))
    p.add_argument("--end", type=date.fromisoformat, default=date.today())
    p.add_argument("--target-pct", type=float, help="NIFTY move as a fraction; default NIFTY_TARGET_PCT")
    p.add_argument("--stop-pct", type=float, help="NIFTY move as a fraction; default SL_PCT_EFFECTIVE")
    p.add_argument("--drift-threshold", type=float, help="opening drift needed for a bias; default 0.002")
    p.add_argument("--drift-candles", type=int, help="5-minute candles in the opening read; default 3")
    p.add_argument("--label", default="", help="suffix for the output folder")
    args = p.parse_args(argv)

    load_environment()
    cfg = BacktestConfig.from_env(target_pct=args.target_pct, stop_pct=args.stop_pct,
                                  drift_threshold_pct=args.drift_threshold, drift_candles=args.drift_candles)
    days, skipped = load_days(args.start, args.end, cfg)
    trades = pd.DataFrame([r for d in days for r in day_trades(d.trade_date, d.session, d.opening, d.prediction, cfg)])
    day_table = pd.DataFrame([day_row(d) for d in days])
    summary = summary_table(trades, day_table, cfg.train_end)

    out = OUTPUT_DIR / (datetime.now().strftime("%Y%m%d_%H%M%S") + (f"_{args.label}" if args.label else ""))
    out.mkdir(parents=True, exist_ok=True)
    trades.to_csv(out / "trades.csv", index=False)
    day_table.to_csv(out / "days.csv", index=False)
    summary.to_csv(out / "summary.csv", index=False)
    pd.Series(skipped, name="reason").rename_axis("trade_date").to_csv(out / "skipped_days.csv")
    (out / "config.txt").write_text(f"{cfg}\nstart={args.start} end={args.end}\n", encoding="utf-8")

    print(f"days traded: {len(days)}, skipped: {len(skipped)}, trades: {len(trades)}")
    view = summary[summary["sample"].isin(["train", "test"])].pivot(index="rule", columns="sample")
    cols = [(m, s) for m in ("trades", "target_pct", "stop_pct", "win_pct", "avg_return_pct") for s in ("train", "test")]
    with pd.option_context("display.width", 200, "display.max_rows", 100):
        print(view[[c for c in cols if c in view.columns]].to_string())
    print(f"\nwritten to {out}")


if __name__ == "__main__":
    main()
