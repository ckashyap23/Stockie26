"""Load the backtest days: clean 5-minute sessions with their daily prediction and opening read."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from intraday_analysis_service.config import BacktestConfig
from intraday_analysis_service.data import build_sessions, connect, load_candles, load_daily_closes, load_predictions
from intraday_analysis_service.signals.opening import OpeningRead, read_opening


@dataclass(frozen=True)
class Day:
    trade_date: date
    session: pd.DataFrame
    prediction: str
    opening: OpeningRead
    prev_close: float | None = None    # official close of the previous trading day
    official_close: float | None = None  # official close of this day (after the session's 15:10 candle)


def load_days(start: date, end: date, cfg: BacktestConfig) -> tuple[list[Day], dict[date, str]]:
    conn = connect()
    try:
        candles = load_candles(conn, start, end, cfg.underlying)
        closes = load_daily_closes(conn, start, end, cfg.underlying)
        predictions = load_predictions(conn, start, end, cfg.model_version, cfg.underlying)
    finally:
        conn.close()

    sessions = build_sessions(candles, cfg.exit_time)
    close_days = list(closes.index)
    days: list[Day] = []
    for day, session in sessions.days.items():
        prior = [d for d in close_days if d < day]
        prediction = predictions["prediction"].get(day)
        if prediction is None:
            sessions.skipped[day] = "no daily prediction"
            continue
        prev_close = float(closes[prior[-1]]) if prior else None
        opening = read_opening(session, prev_close, cfg.drift_candles, cfg.drift_threshold_pct)
        days.append(Day(day, session, prediction, opening, prev_close,
                        float(closes[day]) if day in closes.index else None))
    return days, sessions.skipped


def day_row(d: Day) -> dict:
    o = d.opening
    return dict(trade_date=d.trade_date, prediction=d.prediction, opening_bias=o.bias,
                drift_pct=100 * o.drift_pct, gap_pct=None if o.gap_pct is None else 100 * o.gap_pct,
                open_to_exit_pct=100 * (d.session["close"].iloc[-1] / o.open - 1))
