"""Rules that combine the three inputs: the daily prediction, the opening read and 5-minute patterns.

Every rule trades at most once a day: the first qualifying signal. A pattern completed on candle i is
traded at the open of candle i+1, so nothing after candle i is known at entry.

Filters, for a pattern pointing CALL or PUT:
  any                        the pattern alone
  with_drift                 the opening read has the same bias
  with_prediction            the daily prediction is CALL / PUT and the same way
  with_drift_and_prediction  both agree
  no_position_with_drift     the daily prediction is NO_POSITION and the opening read agrees
Baselines, entered at the first candle after the opening read:
  baseline:drift             the opening bias alone (the drift probe over the window)
  baseline:prediction        the daily prediction alone
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from intraday_analysis_service.backtest.engine import Trade, simulate
from intraday_analysis_service.config import BacktestConfig
from intraday_analysis_service.signals.opening import CALL, PUT, OpeningRead
from intraday_analysis_service.signals.patterns import PATTERNS

FILTERS = ("any", "with_drift", "with_prediction", "with_drift_and_prediction", "no_position_with_drift")
SIDE = {1: CALL, -1: PUT}


def allowed(filter_name: str, side: str, opening: OpeningRead, prediction: str) -> bool:
    drift_ok = opening.bias == side
    pred_ok = prediction == side
    return {
        "any": True,
        "with_drift": drift_ok,
        "with_prediction": pred_ok,
        "with_drift_and_prediction": drift_ok and pred_ok,
        "no_position_with_drift": prediction == "NO_POSITION" and drift_ok,
    }[filter_name]


def day_trades(day: date, session: pd.DataFrame, opening: OpeningRead, prediction: str,
               cfg: BacktestConfig) -> list[dict]:
    rows: list[dict] = []
    first = cfg.drift_candles   # first candle after the opening read

    def record(rule: str, pattern: str, filt: str, trade: Trade, signal_time) -> None:
        rows.append(dict(trade_date=day, rule=rule, pattern=pattern, filter=filt, prediction=prediction,
                         opening_bias=opening.bias, drift_pct=100 * opening.drift_pct,
                         gap_pct=None if opening.gap_pct is None else 100 * opening.gap_pct,
                         signal_time=signal_time, **trade.__dict__))

    if opening.bias:
        record("baseline:drift", "-", "drift", simulate(session, first, opening.bias, cfg.target_pct, cfg.stop_pct),
               session["time"].iloc[first - 1])
    if prediction in (CALL, PUT):
        record("baseline:prediction", "-", "prediction",
               simulate(session, first, prediction, cfg.target_pct, cfg.stop_pct), session["time"].iloc[first - 1])

    times = session["time"]
    for name, fn in PATTERNS.items():
        sig = fn(session)
        candidates = [(i, SIDE[int(v)]) for i, v in enumerate(sig)
                      if v != 0 and i >= first and i + 1 < len(session)
                      and cfg.first_entry <= times.iloc[i + 1] <= cfg.last_entry]
        for filt in FILTERS:
            hit = next(((i, side) for i, side in candidates if allowed(filt, side, opening, prediction)), None)
            if hit:
                i, side = hit
                record(f"{name}:{filt}", name, filt, simulate(session, i + 1, side, cfg.target_pct, cfg.stop_pct),
                       times.iloc[i])
    return rows
