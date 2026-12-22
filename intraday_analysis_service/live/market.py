"""Live market data from Kite: NIFTY spot, today's 5-minute candles and option quotes.

The access token is read from the KiteAccessToken table, which the existing morning kite-token job
refreshes; this module only reads it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))
NIFTY_SPOT = "NSE:NIFTY 50"
NIFTY_TOKEN = 256265


@dataclass(frozen=True)
class Quote:
    symbol: str
    last: float
    bid: float | None
    ask: float | None
    time: datetime


def access_token(conn) -> str:
    with conn.cursor() as cur:
        cur.execute('SELECT access_token FROM "KiteAccessToken" ORDER BY updated_at DESC LIMIT 1')
        row = cur.fetchone()
    token = str(row[0]).strip() if row and row[0] else ""
    if len(token) < 10:
        raise RuntimeError("No Kite access token in KiteAccessToken; the morning kite-token job must run first.")
    return token


class KiteMarket:
    def __init__(self, kite, max_stale_seconds: int = 120):
        self.kite = kite
        self.max_stale_seconds = max_stale_seconds

    @classmethod
    def connect(cls, conn) -> "KiteMarket":
        from kiteconnect import KiteConnect

        api_key = os.getenv("KITE_API_KEY", "")
        if not api_key:
            raise RuntimeError("KITE_API_KEY is not set in .env")
        kite = KiteConnect(api_key=api_key)
        kite.set_access_token(access_token(conn))
        return cls(kite)

    def contract_notes(self, orders: list[dict]) -> list[dict]:
        """Kite's virtual contract note (charges) for orders that were not placed, one note per order."""
        return list(self.kite.get_virtual_contract_note(orders) or [])

    def quote(self, symbol: str) -> Quote:
        raw = (self.kite.quote([symbol]) or {}).get(symbol)
        if not raw or not raw.get("last_price"):
            raise RuntimeError(f"No Kite quote for {symbol}")
        ts = raw.get("timestamp") or raw.get("last_trade_time") or datetime.now(IST)
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        ts = (ts if ts.tzinfo else ts.replace(tzinfo=IST)).astimezone(IST)
        age = (datetime.now(IST) - ts).total_seconds()
        if age > self.max_stale_seconds:
            raise RuntimeError(f"Stale quote for {symbol}: {age:.0f}s old")
        depth = raw.get("depth") or {}
        bid = (depth.get("buy") or [{}])[0].get("price") or None
        ask = (depth.get("sell") or [{}])[0].get("price") or None
        return Quote(symbol, float(raw["last_price"]), _f(bid), _f(ask), ts)

    def spot(self) -> Quote:
        return self.quote(NIFTY_SPOT)

    def candles_5m(self, day: date, until: time) -> pd.DataFrame:
        """Today's (or a past day's) NIFTY 5-minute candles from 09:15 up to, not including, `until`."""
        start = datetime.combine(day, time(9, 15))
        end = datetime.combine(day, until)
        rows = self.kite.historical_data(NIFTY_TOKEN, start, end, "5minute")
        df = pd.DataFrame(rows)
        if df.empty:
            return pd.DataFrame(columns=["time", "open", "high", "low", "close"])
        df["time"] = pd.to_datetime(df["date"]).dt.time
        return df[df["time"] < until][["time", "open", "high", "low", "close"]].reset_index(drop=True)


def _f(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None
