"""Intraday momentum: does the morning's move predict the last half hour?

    python -m intraday_analysis_service.backtest.momentum

Adapted from the published intraday-momentum effect (the first half hour's return predicts the last
half hour's, most strongly on volatile days). Per day, all from 5-minute candles:

  predictors   first_30m       previous official close -> close of the 09:40 candle (09:45), gap included
               open_30m        day open -> 09:45, gap excluded
               mid_1415        close of the 14:10 candle (14:15) -> open of the 14:45 candle
  outcome      last_30m        open of the 14:45 candle -> close of the 15:10 candle (15:15)
               to_official     open of the 14:45 candle -> official close (includes 15:15-15:30)

The trade: at 14:45 go the way of the predictor when |predictor| >= a threshold, exit at 15:15.
Going the other way gives exactly minus the return, so the edge test is whether the mean signed return
is above zero (t-statistic), and net subtracts --cost-pct per trade.

Volatile days: the first 30 minutes' high-low range is in the top third, with the cut-off set on the
training years only, so it is known at 09:45 without looking ahead.
"""
from __future__ import annotations

import argparse
import math
from datetime import date, datetime, time

import numpy as np
import pandas as pd

from intraday_analysis_service.backtest.dataset import Day, load_days
from intraday_analysis_service.config import OUTPUT_DIR, BacktestConfig, load_environment

PREDICTORS = ("first_30m", "open_30m", "mid_1415")
OUTCOMES = ("last_30m", "to_official")
THRESHOLDS = (0.0, 0.25, 0.50)   # |predictor| in percent


def _idx(session: pd.DataFrame, t: time) -> int:
    hits = np.flatnonzero(session["time"].to_numpy() == t)
    if not len(hits):
        raise ValueError(f"no {t} candle")
    return int(hits[0])


def day_returns(day: Day) -> dict | None:
    s = day.session
    try:
        c0945 = s["close"].iloc[_idx(s, time(9, 40))]
        c1415 = s["close"].iloc[_idx(s, time(14, 10))]
        o1445 = s["open"].iloc[_idx(s, time(14, 45))]
        c1515 = s["close"].iloc[_idx(s, time(15, 10))]
    except ValueError:
        return None
    first = s.iloc[: _idx(s, time(9, 40)) + 1]
    day_open = s["open"].iloc[0]
    pct = lambda a, b: 100 * (b / a - 1)
    return dict(
        trade_date=day.trade_date, prediction=day.prediction,
        first_30m=pct(day.prev_close, c0945) if day.prev_close else np.nan,
        open_30m=pct(day_open, c0945),
        mid_1415=pct(c1415, o1445),
        last_30m=pct(o1445, c1515),
        to_official=pct(o1445, day.official_close) if day.official_close else np.nan,
        range_30m=100 * (first["high"].max() - first["low"].min()) / day_open,
    )


def _stats(x: pd.Series, y: pd.Series, threshold: float, cost: float) -> dict:
    ok = x.notna() & y.notna()
    x, y = x[ok], y[ok]
    if len(x) < 10:
        return dict(days=len(x))
    slope = np.polyfit(x, y, 1)[0]
    resid = y - np.polyval(np.polyfit(x, y, 1), x)
    se = math.sqrt((resid ** 2).sum() / (len(x) - 2) / ((x - x.mean()) ** 2).sum())
    pick = x.abs() >= threshold
    signed = (np.sign(x[pick]) * y[pick])[np.sign(x[pick]) != 0]
    n = len(signed)
    t = signed.mean() / (signed.std(ddof=1) / math.sqrt(n)) if n > 2 and signed.std(ddof=1) > 0 else np.nan
    return dict(days=len(x), corr=round(x.corr(y), 3), slope=round(slope, 4), slope_t=round(slope / se, 2),
                trades=n, hit_pct=round(100 * (signed > 0).mean(), 1) if n else np.nan,
                avg_gross=round(signed.mean(), 4) if n else np.nan, trade_t=round(t, 2),
                avg_net=round(signed.mean() - 100 * cost, 4) if n else np.nan)


def analyse(table: pd.DataFrame, train_end: date, cost: float) -> pd.DataFrame:
    table = table.assign(sample=np.where(pd.to_datetime(table["trade_date"]).dt.date <= train_end, "train", "test"))
    cut = table.loc[table["sample"] == "train", "range_30m"].quantile(2 / 3)
    table["volatile"] = table["range_30m"] >= cut
    groups = {
        "all": table.index == table.index,
        "no_position": table["prediction"] == "NO_POSITION",
        "volatile": table["volatile"],
        "volatile_no_position": table["volatile"] & (table["prediction"] == "NO_POSITION"),
    }
    out = []
    for gname, mask in groups.items():
        for sample in ("train", "test"):
            sub = table[mask & (table["sample"] == sample)]
            for p in PREDICTORS:
                for o in OUTCOMES:
                    for th in THRESHOLDS:
                        out.append(dict(group=gname, sample=sample, predictor=p, outcome=o, threshold=th,
                                        **_stats(sub[p], sub[o], th, cost)))
    res = pd.DataFrame(out)
    res.attrs["volatile_cut_pct"] = cut
    return res


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start", type=date.fromisoformat, default=date(2024, 1, 1))
    p.add_argument("--end", type=date.fromisoformat, default=date.today())
    p.add_argument("--cost-pct", type=float, default=0.0002, help="cost per trade as a fraction of NIFTY")
    p.add_argument("--label", default="momentum")
    args = p.parse_args(argv)

    load_environment()
    cfg = BacktestConfig.from_env()
    days, skipped = load_days(args.start, args.end, cfg)
    table = pd.DataFrame([r for d in days if (r := day_returns(d))])
    res = analyse(table, cfg.train_end, args.cost_pct)

    out = OUTPUT_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{args.label}"
    out.mkdir(parents=True, exist_ok=True)
    table.to_csv(out / "days.csv", index=False)
    res.to_csv(out / "summary.csv", index=False)
    print(f"days: {len(table)}, skipped: {len(skipped)}, volatile cut (first-30m range): "
          f"{res.attrs['volatile_cut_pct']:.3f}%")
    view = res[(res["outcome"] == "last_30m")]
    with pd.option_context("display.width", 250, "display.max_rows", 200):
        print(view.drop(columns="outcome").to_string(index=False))
    print(f"written to {out}")


if __name__ == "__main__":
    main()
