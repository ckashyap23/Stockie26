"""The opening read: gap from the previous close and the drift over the first few 5-minute candles.

This extends the drift probe (first 5-minute candle) to a window of candles, 15 minutes by default.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

CALL, PUT = "CALL", "PUT"


@dataclass(frozen=True)
class OpeningRead:
    open: float
    drift_pct: float          # close of the last window candle / day open - 1
    gap_pct: float | None     # day open / previous official close - 1
    range_high: float
    range_low: float
    bias: str | None          # CALL, PUT or None when |drift| is below the threshold


def read_opening(session: pd.DataFrame, prev_close: float | None, candles: int, threshold: float) -> OpeningRead:
    window = session.iloc[:candles]
    day_open = float(window["open"].iloc[0])
    drift = float(window["close"].iloc[-1]) / day_open - 1
    gap = day_open / prev_close - 1 if prev_close else None
    bias = CALL if drift >= threshold else PUT if drift <= -threshold else None
    return OpeningRead(day_open, drift, gap, float(window["high"].max()), float(window["low"].min()), bias)
