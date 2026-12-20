"""Candlestick patterns on 5-minute candles.

Each function takes one session (columns open, high, low, close in time order) and returns a Series:
+1 bullish, -1 bearish, 0 nothing, at the candle that completes the pattern. A value at candle i uses
only candles up to and including i, so a trade on it can enter at the next candle's open.
"""
from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd

MIN_RANGE_PCT = 0.0002   # ignore candles narrower than 0.02% of price (about 5 NIFTY points)
AVG_WINDOW = 12          # one hour of candles for "bigger than usual"


def _parts(s: pd.DataFrame):
    o, h, l, c = (s[k].astype(float) for k in ("open", "high", "low", "close"))
    body = (c - o).abs()
    rng = h - l
    upper = h - np.maximum(o, c)
    lower = np.minimum(o, c) - l
    real = rng >= MIN_RANGE_PCT * c
    return o, h, l, c, body, rng, upper, lower, real


def _signal(bull: pd.Series, bear: pd.Series) -> pd.Series:
    out = np.where(bull.fillna(False), 1, np.where(bear.fillna(False), -1, 0))
    return pd.Series(out, index=bull.index, dtype=int)


def engulfing(s: pd.DataFrame) -> pd.Series:
    o, h, l, c, body, rng, *_ , real = _parts(s)
    po, pc, pbody = o.shift(1), c.shift(1), body.shift(1)
    bull = real & (pc < po) & (c > o) & (c >= po) & (o <= pc) & (body > pbody)
    bear = real & (pc > po) & (c < o) & (c <= po) & (o >= pc) & (body > pbody)
    return _signal(bull, bear)


def pin_bar(s: pd.DataFrame) -> pd.Series:
    """Hammer after a fall (bullish) and shooting star after a rise (bearish)."""
    o, h, l, c, body, rng, upper, lower, real = _parts(s)
    b = body.clip(lower=0.1 * rng)
    fell, rose = c.shift(1) < c.shift(4), c.shift(1) > c.shift(4)
    bull = real & fell & (lower >= 2 * b) & (upper <= b)
    bear = real & rose & (upper >= 2 * b) & (lower <= b)
    return _signal(bull, bear)


def three_in_a_row(s: pd.DataFrame) -> pd.Series:
    """Three soldiers / three crows: three same-colour candles, each closing further on, near its extreme."""
    o, h, l, c, body, rng, upper, lower, real = _parts(s)
    up = real & (c > o) & (upper <= 0.3 * rng)
    down = real & (c < o) & (lower <= 0.3 * rng)
    bull = up & up.shift(1, fill_value=False) & up.shift(2, fill_value=False) & (c > c.shift(1)) & (c.shift(1) > c.shift(2))
    bear = down & down.shift(1, fill_value=False) & down.shift(2, fill_value=False) & (c < c.shift(1)) & (c.shift(1) < c.shift(2))
    return _signal(bull, bear)


def inside_bar_breakout(s: pd.DataFrame) -> pd.Series:
    """Candle i-1 sits inside candle i-2; candle i closes beyond i-2's high (bullish) or low (bearish)."""
    o, h, l, c, *_ = _parts(s)
    inside = (h.shift(1) <= h.shift(2)) & (l.shift(1) >= l.shift(2))
    return _signal(inside & (c > h.shift(2)), inside & (c < l.shift(2)))


def star(s: pd.DataFrame) -> pd.Series:
    """Morning star (bullish) and evening star (bearish)."""
    o, h, l, c, body, rng, upper, lower, real = _parts(s)
    big = real.shift(2, fill_value=False) & (body.shift(2) >= 0.5 * rng.shift(2))
    small = body.shift(1) <= 0.3 * body.shift(2)
    mid = (o.shift(2) + c.shift(2)) / 2
    bull = big & small & (c.shift(2) < o.shift(2)) & (c > o) & (c > mid)
    bear = big & small & (c.shift(2) > o.shift(2)) & (c < o) & (c < mid)
    return _signal(bull, bear)


def strong_candle(s: pd.DataFrame) -> pd.Series:
    """A near-marubozu at least 1.5x the average range of the previous hour: a small spike."""
    o, h, l, c, body, rng, upper, lower, real = _parts(s)
    avg = rng.shift(1).rolling(AVG_WINDOW, min_periods=6).mean()
    spike = real & (body >= 0.8 * rng) & (rng >= 1.5 * avg)
    return _signal(spike & (c > o), spike & (c < o))


PATTERNS: dict[str, Callable[[pd.DataFrame], pd.Series]] = {
    "engulfing": engulfing,
    "pin_bar": pin_bar,
    "three_in_a_row": three_in_a_row,
    "inside_bar_breakout": inside_bar_breakout,
    "star": star,
    "strong_candle": strong_candle,
}
