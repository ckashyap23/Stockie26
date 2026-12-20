"""Read-only access to the shared database: 5-minute candles, daily closes and the daily prediction."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time

import pandas as pd
import psycopg2

from intraday_analysis_service.config import BacktestConfig, database_url

SESSION_START = time(9, 15)


def connect(readonly: bool = True):
    """Research reads use a read-only connection. Only the paper-trade jobs (live/) write, and only to
    the module's own table, IntradayPaperTrade."""
    conn = psycopg2.connect(database_url())
    conn.set_session(readonly=readonly, autocommit=True)
    return conn


def load_candles(conn, start: date, end: date, underlying: str = "NIFTY") -> pd.DataFrame:
    sql = """SELECT trade_date, candle_time, open_price, high_price, low_price, close_price
             FROM "UnderlyingCandle5m"
             WHERE underlying = %s AND trade_date BETWEEN %s AND %s ORDER BY candle_time"""
    with conn.cursor() as cur:
        cur.execute(sql, (underlying, start, end))
        df = pd.DataFrame(cur.fetchall(), columns=["trade_date", "ts", "open", "high", "low", "close"])
    df[["open", "high", "low", "close"]] = df[["open", "high", "low", "close"]].astype(float)
    df["time"] = pd.to_datetime(df["ts"]).dt.time
    return df.drop(columns="ts")


def load_daily_closes(conn, start: date, end: date, underlying: str = "NIFTY") -> pd.Series:
    """Official daily closes, indexed by trade_date, including the day before start for the gap."""
    sql = """SELECT trade_date, close_price FROM "UnderlyingSnapshot"
             WHERE underlying = %s AND trade_date BETWEEN %s::date - 10 AND %s ORDER BY trade_date"""
    with conn.cursor() as cur:
        cur.execute(sql, (underlying, start, end))
        rows = cur.fetchall()
    return pd.Series({d: float(c) for d, c in rows}, name="close", dtype=float)


def load_predictions(conn, start: date, end: date, model_version: str = "cascade_v1",
                     symbol: str = "NIFTY") -> pd.DataFrame:
    """The daily prediction for each trade day (the row whose next_trade_date is that day)."""
    sql = """SELECT next_trade_date, effective_prediction, primary_strategy
             FROM "NiftyPrediction"
             WHERE symbol = %s AND model_version = %s AND next_trade_date BETWEEN %s AND %s"""
    with conn.cursor() as cur:
        cur.execute(sql, (symbol, model_version, start, end))
        df = pd.DataFrame(cur.fetchall(), columns=["trade_date", "prediction", "primary_strategy"])
    df["prediction"] = df["prediction"].fillna("NO_POSITION")
    return df.set_index("trade_date")


@dataclass
class Sessions:
    days: dict[date, pd.DataFrame] = field(default_factory=dict)
    skipped: dict[date, str] = field(default_factory=dict)


def build_sessions(candles: pd.DataFrame, exit_time: time) -> Sessions:
    """One clean 09:15..exit_time frame per day; days with missing or filled-in candles are skipped.

    A filled-in candle has open == high == low == close; real NIFTY candles almost never do.
    """
    out = Sessions()
    expected = _expected_count(exit_time)
    for day, frame in candles.groupby("trade_date", sort=True):
        s = frame[(frame["time"] >= SESSION_START) & (frame["time"] <= exit_time)].reset_index(drop=True)
        if len(s) != expected or s["time"].iloc[0] != SESSION_START:
            out.skipped[day] = f"{len(s)} of {expected} candles"
            continue
        flat = (s["open"] == s["high"]) & (s["high"] == s["low"]) & (s["low"] == s["close"])
        if flat.any():
            out.skipped[day] = f"{int(flat.sum())} filled-in candles"
            continue
        out.days[day] = s[["time", "open", "high", "low", "close"]]
    return out


def _expected_count(exit_time: time) -> int:
    minutes = (exit_time.hour * 60 + exit_time.minute) - (SESSION_START.hour * 60 + SESSION_START.minute)
    return minutes // 5 + 1
