"""Big-day flag for NIFTY, scored at 09:20 IST on trade day D.

A big day is one where NIFTY gets at least 0.6% away from its 09:15 open, in either direction, at some
point before 15:10. The flag says nothing about direction and does not change the daily prediction.
The morning prediction job stores it in BigDayFlag; paper entry buys an at-the-money straddle on a day
whose prediction is NO_POSITION and whose flag is set (see execution/straddle.py).

Every input is known by 09:20 on D:
    gift_preopen_abs_pct        |GIFT NIFTY 09:10 / 08:55 - 1|                     (GiftNiftySnapshot, D)
    first_candle_range_pct      (high - low) / open of the NIFTY 09:15 candle       (UnderlyingCandle5m, D)
    first_candle_abs_drift_pct  |close - open| / open of the same candle
    vix_prev_close              India VIX on the signal row                          (NiftyPrediction, D-1)
    atr_pct                     atr14 / close_1515                                   (SignalFeatureDaily, D-1)
    prev_range_pct              (high_day - low_day) / open_915                      (SignalFeatureDaily, D-1)
    avg_range_5d_pct            mean of prev_range_pct over the last 5 signal rows   (SignalFeatureDaily, <= D-1)

The coefficients live in bigday_flag_v1.json and were fitted on 2024-2025 only. A day with any input
missing is not scored (status MISSING_INPUTS) and is never flagged.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

MODEL_PATH = Path(__file__).with_name("bigday_flag_v1.json")
NO_POSITION = "NO_POSITION"
AVG_RANGE_DAYS = 5


@dataclass(frozen=True)
class FlagScore:
    score: float | None
    threshold: float
    flagged: bool
    missing: tuple[str, ...]

    @property
    def status(self) -> str:
        return "MISSING_INPUTS" if self.missing else "SCORED"


@lru_cache(maxsize=None)
def load_model(path: Path = MODEL_PATH) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def score_inputs(inputs: Mapping[str, float | None], model: Mapping[str, Any] | None = None) -> FlagScore:
    """Logistic score of the standardised inputs; flagged when the score reaches the model threshold."""
    model = model or load_model()
    threshold = float(model["threshold"])
    missing = tuple(f["name"] for f in model["features"] if _missing(inputs.get(f["name"])))
    if missing:
        return FlagScore(score=None, threshold=threshold, flagged=False, missing=missing)
    z = float(model["intercept"])
    for f in model["features"]:
        z += float(f["weight"]) * (float(inputs[f["name"]]) - float(f["mean"])) / float(f["std"])
    score = 1.0 / (1.0 + math.exp(-z))
    return FlagScore(score=score, threshold=threshold, flagged=score >= threshold, missing=())


def wants_straddle(effective_prediction: str | None, flag_row: Mapping[str, Any] | None) -> bool:
    """Trade the straddle only when the daily prediction is NO_POSITION and the day's flag was scored and set."""
    return (
        effective_prediction == NO_POSITION
        and flag_row is not None
        and flag_row.get("status") == "SCORED"
        and bool(flag_row.get("flagged"))
    )


def build_inputs(
    first_candle: Mapping[str, float] | None,
    gift: Mapping[str, float | None] | None,
    vix_prev_close: float | None,
    signal_rows: list[Mapping[str, Any]],
    signal_date: date,
) -> dict[str, float | None]:
    """Turn raw rows into the model inputs. signal_rows are SignalFeatureDaily rows, newest first."""
    out: dict[str, float | None] = {name: None for name in (
        "gift_preopen_abs_pct", "first_candle_range_pct", "first_candle_abs_drift_pct", "vix_prev_close",
        "atr_pct", "prev_range_pct", "avg_range_5d_pct")}
    if first_candle and _positive(first_candle.get("open")):
        o = float(first_candle["open"])
        out["first_candle_range_pct"] = (float(first_candle["high"]) - float(first_candle["low"])) / o * 100
        out["first_candle_abs_drift_pct"] = abs(float(first_candle["close"]) - o) / o * 100
    if gift and _positive(gift.get("gift_0855")) and _positive(gift.get("gift_0910")):
        out["gift_preopen_abs_pct"] = abs(float(gift["gift_0910"]) / float(gift["gift_0855"]) - 1) * 100
    if not _missing(vix_prev_close):
        out["vix_prev_close"] = float(vix_prev_close)
    ranges = [_range_pct(r) for r in signal_rows[:AVG_RANGE_DAYS]]
    if signal_rows and signal_rows[0].get("signal_date") == signal_date:
        latest = signal_rows[0]
        if _positive(latest.get("atr14")) and _positive(latest.get("close_1515")):
            out["atr_pct"] = float(latest["atr14"]) / float(latest["close_1515"]) * 100
        out["prev_range_pct"] = ranges[0]
    if len(ranges) == AVG_RANGE_DAYS and all(r is not None for r in ranges) and out["prev_range_pct"] is not None:
        out["avg_range_5d_pct"] = sum(ranges) / AVG_RANGE_DAYS
    return out


def record_bigday_flag(db, trade_date: date, signal_date: date, vix_prev_close: float | None,
                       symbol: str = "NIFTY", write: bool = True) -> dict[str, Any]:
    """Score the flag for trade_date and store it in BigDayFlag (called by the prediction job)."""
    model = load_model()
    inputs = load_inputs(db.conn, trade_date, signal_date, vix_prev_close, symbol)
    flag = score_inputs(inputs, model)
    row = {
        "symbol": symbol.upper(), "trade_date": trade_date, "flag_version": model["flag_version"],
        "signal_date": signal_date, "score": flag.score, "threshold": flag.threshold,
        "flagged": flag.flagged, "status": flag.status, "missing_inputs": ", ".join(flag.missing) or None,
        "inputs": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in inputs.items()},
    }
    if write:
        db.upsert_bigday_flag(row)
    return row


def load_inputs(conn, trade_date: date, signal_date: date, vix_prev_close: float | None,
                symbol: str = "NIFTY") -> dict[str, float | None]:
    """Read the raw rows for trade_date from the database and build the inputs."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT open_price, high_price, low_price, close_price FROM "UnderlyingCandle5m"
               WHERE underlying = %s AND trade_date = %s AND candle_time::time = '09:15:00'""",
            (symbol, trade_date),
        )
        row = cur.fetchone()
        first_candle = dict(zip(("open", "high", "low", "close"), row)) if row else None
        cur.execute('SELECT gift_0855, gift_0910 FROM "GiftNiftySnapshot" WHERE trade_date = %s', (trade_date,))
        row = cur.fetchone()
        gift = {"gift_0855": row[0], "gift_0910": row[1]} if row else None
        cur.execute(
            """SELECT signal_date, open_915, high_day, low_day, close_1515, atr14 FROM "SignalFeatureDaily"
               WHERE symbol = %s AND signal_date <= %s ORDER BY signal_date DESC LIMIT %s""",
            (symbol, signal_date, AVG_RANGE_DAYS),
        )
        cols = ("signal_date", "open_915", "high_day", "low_day", "close_1515", "atr14")
        signal_rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return build_inputs(first_candle, gift, vix_prev_close, signal_rows, signal_date)


def _range_pct(row: Mapping[str, Any]) -> float | None:
    if not _positive(row.get("open_915")) or _missing(row.get("high_day")) or _missing(row.get("low_day")):
        return None
    return (float(row["high_day"]) - float(row["low_day"])) / float(row["open_915"]) * 100


def _missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        return math.isnan(float(value))
    except (TypeError, ValueError):
        return True


def _positive(value: Any) -> bool:
    return not _missing(value) and float(value) > 0
