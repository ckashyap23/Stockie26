"""Short trades on 5-minute patterns: small targets, a holding limit, several trades a day.

    python -m intraday_analysis_service.backtest.scalp --days no_position

For each setting (target, stop, longest hold), pattern and filter, every qualifying pattern is traded
in turn: a pattern completed on candle i enters at the open of candle i+1, and the next trade can only
come from a pattern completed on or after the previous trade's exit candle.

The edge test: every trade is also simulated in the opposite direction from the same entry, with the
same exits. A pattern with no information does as well (or as badly) the other way round, so the edge is
the pattern side's return minus the opposite side's, with a paired t-statistic.

Costs: return_pct is the gross NIFTY move. net subtracts --cost-pct per trade (default 0.02% of NIFTY,
about 5 points: spread, brokerage and charges on an at-the-money option of delta about 0.5).
A candle that reaches the target and the stop counts as a stop; best_case_pct counts it as a target, so
the truth lies between the two.
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import pandas as pd

from intraday_analysis_service.backtest.dataset import Day, load_days
from intraday_analysis_service.backtest.engine import opposite, simulate
from intraday_analysis_service.backtest.rules import SIDE, allowed
from intraday_analysis_service.config import OUTPUT_DIR, BacktestConfig, load_environment
from intraday_analysis_service.signals.patterns import PATTERNS

FILTERS = ("any", "with_drift")
TARGETS = (0.0010, 0.0015, 0.0020, 0.0030)
HOLDS = (3, 6, 12)   # candles: 15, 30, 60 minutes


@dataclass(frozen=True)
class Setting:
    target_pct: float
    stop_pct: float
    max_hold: int

    @property
    def name(self) -> str:
        return f"t{100 * self.target_pct:.2f}_s{100 * self.stop_pct:.2f}_{5 * self.max_hold}m"


def default_settings() -> list[Setting]:
    return [Setting(t, t, h) for t in TARGETS for h in HOLDS]


def scalp_day(day: Day, cfg: BacktestConfig, settings: list[Setting]) -> list[dict]:
    s, times, first = day.session, day.session["time"], cfg.drift_candles
    signals = {name: fn(s).to_numpy() for name, fn in PATTERNS.items()}
    rows: list[dict] = []
    for st in settings:
        for name, sig in signals.items():
            for filt in FILTERS:
                next_free = first
                for i in range(first, len(s) - 1):
                    if sig[i] == 0 or i < next_free or not (cfg.first_entry <= times.iloc[i + 1] <= cfg.last_entry):
                        continue
                    side = SIDE[int(sig[i])]
                    if not allowed(filt, side, day.opening, day.prediction):
                        continue
                    t = simulate(s, i + 1, side, st.target_pct, st.stop_pct, st.max_hold)
                    o = simulate(s, i + 1, opposite(side), st.target_pct, st.stop_pct, st.max_hold)
                    rows.append(dict(trade_date=day.trade_date, setting=st.name, pattern=name, filter=filt,
                                     prediction=day.prediction, signal_time=times.iloc[i], side=side,
                                     entry_time=t.entry_time, exit_time=t.exit_time, exit_reason=t.exit_reason,
                                     both_hit=t.both_hit, return_pct=t.return_pct,
                                     best_case_pct=100 * st.target_pct if t.both_hit else t.return_pct,
                                     opposite_return_pct=o.return_pct))
                    next_free = t.exit_idx
    return rows


def summarise(trades: pd.DataFrame, n_days: dict[str, int], train_end: date, cost_pct: float) -> pd.DataFrame:
    trades = trades.assign(sample=np.where(pd.to_datetime(trades["trade_date"]).dt.date <= train_end, "train", "test"))
    out = []
    for (setting, pattern, filt, sample), g in trades.groupby(["setting", "pattern", "filter", "sample"]):
        diff = g["return_pct"] - g["opposite_return_pct"]
        n = len(g)
        t_stat = diff.mean() / (diff.std(ddof=1) / math.sqrt(n)) if n > 2 and diff.std(ddof=1) > 0 else np.nan
        reasons = g["exit_reason"].value_counts(normalize=True)
        out.append(dict(
            setting=setting, pattern=pattern, filter=filt, sample=sample, trades=n,
            per_day=round(n / n_days[sample], 2),
            target_pct=round(100 * reasons.get("TARGET", 0), 1), stop_pct=round(100 * reasons.get("STOP", 0), 1),
            both_hit_pct=round(100 * g["both_hit"].mean(), 1),
            avg_gross=round(g["return_pct"].mean(), 4), avg_best_case=round(g["best_case_pct"].mean(), 4),
            avg_net=round(g["return_pct"].mean() - 100 * cost_pct, 4),
            avg_opposite=round(g["opposite_return_pct"].mean(), 4),
            edge=round(diff.mean(), 4), edge_t=round(t_stat, 2),
            net_per_day=round((g["return_pct"].sum() - n * 100 * cost_pct) / n_days[sample], 4),
        ))
    return pd.DataFrame(out)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start", type=date.fromisoformat, default=date(2024, 1, 1))
    p.add_argument("--end", type=date.fromisoformat, default=date.today())
    p.add_argument("--days", choices=("no_position", "all"), default="no_position")
    p.add_argument("--cost-pct", type=float, default=0.0002, help="cost per trade as a fraction of NIFTY")
    p.add_argument("--label", default="scalp")
    args = p.parse_args(argv)

    load_environment()
    cfg = BacktestConfig.from_env()
    days, skipped = load_days(args.start, args.end, cfg)
    if args.days == "no_position":
        days = [d for d in days if d.prediction == "NO_POSITION"]
    settings = default_settings()
    trades = pd.DataFrame([r for d in days for r in scalp_day(d, cfg, settings)])
    n_days = {"train": sum(d.trade_date <= cfg.train_end for d in days)}
    n_days["test"] = len(days) - n_days["train"]
    summary = summarise(trades, n_days, cfg.train_end, args.cost_pct)

    ranges = pd.concat([(d.session["high"] - d.session["low"]) / d.session["close"] * 100 for d in days])
    out = OUTPUT_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{args.label}"
    out.mkdir(parents=True, exist_ok=True)
    trades.to_csv(out / "trades.csv", index=False)
    summary.to_csv(out / "summary.csv", index=False)
    (out / "config.txt").write_text(f"{cfg}\ndays={args.days} cost_pct={args.cost_pct} start={args.start} "
                                    f"end={args.end}\n", encoding="utf-8")
    print(f"days: {len(days)} (train {n_days['train']}, test {n_days['test']}), skipped: {len(skipped)}, "
          f"trades: {len(trades)}")
    print(f"5-minute candle range, % of NIFTY: median {ranges.median():.3f}, 75th pct {ranges.quantile(.75):.3f}")
    print(f"written to {out}")


if __name__ == "__main__":
    main()
