"""Summaries of backtest trades: one row per rule and sample (train, test, each year)."""
from __future__ import annotations

from datetime import date

import pandas as pd


def summarise(trades: pd.DataFrame, n_days: int) -> dict:
    if trades.empty:
        return dict(trades=0)
    reasons = trades["exit_reason"].value_counts(normalize=True)
    wins = (trades["return_pct"] > 0).mean()
    return dict(
        trades=len(trades),
        fire_rate_pct=round(100 * len(trades) / n_days, 1) if n_days else None,
        target_pct=round(100 * reasons.get("TARGET", 0.0), 1),
        stop_pct=round(100 * reasons.get("STOP", 0.0), 1),
        time_pct=round(100 * reasons.get("TIME", 0.0), 1),
        win_pct=round(100 * wins, 1),
        avg_return_pct=round(trades["return_pct"].mean(), 3),
        median_return_pct=round(trades["return_pct"].median(), 3),
        avg_best_pct=round(trades["best_pct"].mean(), 3),
    )


def summary_table(trades: pd.DataFrame, days: pd.DataFrame, train_end: date) -> pd.DataFrame:
    """days: one row per traded session with trade_date and prediction (to count the days each rule could fire on)."""
    trades = trades.assign(sample=_sample(trades["trade_date"], train_end), year=_year(trades["trade_date"]))
    days = days.assign(sample=_sample(days["trade_date"], train_end), year=_year(days["trade_date"]))
    out = []
    for rule, group in trades.groupby("rule", sort=True):
        for label, sub, pool in [("train", group[group["sample"] == "train"], days[days["sample"] == "train"]),
                                 ("test", group[group["sample"] == "test"], days[days["sample"] == "test"])] + \
                                [(str(y), group[group["year"] == y], days[days["year"] == y])
                                 for y in sorted(days["year"].unique())]:
            out.append(dict(rule=rule, sample=label, **summarise(sub, len(pool))))
    return pd.DataFrame(out)


def _sample(dates: pd.Series, train_end: date) -> pd.Series:
    return pd.Series(["train" if d <= train_end else "test" for d in dates], index=dates.index)


def _year(dates: pd.Series) -> pd.Series:
    return pd.Series([d.year for d in dates], index=dates.index)
