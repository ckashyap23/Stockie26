"""Simulate one long-option-style trade on the NIFTY index path.

Entry at the open of the entry candle. Each candle from there on is checked for the stop first and then
the target, so a candle that reaches both counts as a stop (both_hit marks it: with 5-minute candles the
order inside the candle is unknown). Otherwise the trade exits at the close of the last candle it may
hold: max_hold candles after entry (HOLD), or the session's last candle (TIME).
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Trade:
    side: str
    entry_time: object
    entry_price: float
    exit_time: object
    exit_price: float
    exit_reason: str          # TARGET, STOP, HOLD or TIME
    return_pct: float         # NIFTY move in the trade's favour, percent
    best_pct: float           # most favourable move reached, percent
    worst_pct: float          # most adverse move reached, percent
    both_hit: bool = False    # the exit candle reached the target and the stop
    exit_idx: int = -1        # index of the exit candle in the session


def opposite(side: str) -> str:
    return "PUT" if side == "CALL" else "CALL"


def simulate(session: pd.DataFrame, entry_idx: int, side: str, target_pct: float, stop_pct: float,
             max_hold: int | None = None) -> Trade:
    sign = 1 if side == "CALL" else -1
    entry = float(session["open"].iloc[entry_idx])
    target = entry * (1 + sign * target_pct)
    stop = entry * (1 - sign * stop_pct)
    end = len(session) if max_hold is None else min(len(session), entry_idx + max_hold)
    best = worst = 0.0
    path = session.iloc[entry_idx:end]
    for offset, row in enumerate(path.itertuples(index=False)):
        fav = (row.high - entry) if sign == 1 else (entry - row.low)
        adv = (entry - row.low) if sign == 1 else (row.high - entry)
        best, worst = max(best, fav), max(worst, adv)
        hit_stop = (row.low <= stop) if sign == 1 else (row.high >= stop)
        hit_target = (row.high >= target) if sign == 1 else (row.low <= target)
        if hit_stop:
            return _trade(side, session, entry_idx, entry, row.time, stop, "STOP", sign, best, worst,
                          hit_target, entry_idx + offset)
        if hit_target:
            return _trade(side, session, entry_idx, entry, row.time, target, "TARGET", sign, best, worst,
                          False, entry_idx + offset)
    last = path.iloc[-1]
    reason = "TIME" if end == len(session) else "HOLD"
    return _trade(side, session, entry_idx, entry, last["time"], float(last["close"]), reason, sign, best, worst,
                  False, end - 1)


def _trade(side, session, entry_idx, entry, exit_time, exit_price, reason, sign, best, worst, both, exit_idx) -> Trade:
    return Trade(side, session["time"].iloc[entry_idx], entry, exit_time, float(exit_price), reason,
                 100 * sign * (exit_price - entry) / entry, 100 * best / entry, -100 * worst / entry,
                 bool(both), int(exit_idx))
