"""Refresh bid/ask/last price of near-the-money contracts from a live Kite quote.

The 09:15 option snapshot is taken seconds after the opening auction, when market
makers have not yet tightened their quotes. The spread is the cost of trading now,
so the live selection re-reads it shortly before entry. Greeks and IV stay from the
stored 09:15 calculation; volume/open interest come from the previous session.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date
from typing import Any, Callable

from .schema import OptionContract

logger = logging.getLogger(__name__)

QuoteFetcher = Callable[[list[str]], dict[str, Any]]

REFRESH_MAX_DTE = 45
REFRESH_STRIKE_BAND_PCT = 0.05


def refresh_contract_quotes(
    contracts: list[OptionContract],
    fetch_quotes: QuoteFetcher,
    spot_price: float,
    trade_date: str,
    exchange: str = "NFO",
) -> tuple[list[OptionContract], int]:
    """Return (contracts, refreshed_count). On any fetch failure the input is returned unchanged."""
    if spot_price <= 0:
        return contracts, 0
    today = date.fromisoformat(str(trade_date)[:10])
    keys: dict[str, int] = {}
    for idx, contract in enumerate(contracts):
        dte = (date.fromisoformat(contract.expiry[:10]) - today).days
        if dte < 0 or dte > REFRESH_MAX_DTE:
            continue
        if abs(contract.strike - spot_price) / spot_price > REFRESH_STRIKE_BAND_PCT:
            continue
        keys[f"{exchange}:{contract.tradingsymbol}"] = idx
    if not keys:
        return contracts, 0
    try:
        quotes = fetch_quotes(list(keys)) or {}
    except Exception as exc:  # noqa: BLE001 - fall back to the stored snapshot
        logger.warning("live option quote refresh failed, using stored snapshot: %s", exc)
        return contracts, 0

    output = list(contracts)
    refreshed = 0
    for key, idx in keys.items():
        quote = quotes.get(key)
        if not quote:
            continue
        bid = _best_price(quote, "buy")
        ask = _best_price(quote, "sell")
        last = _positive(quote.get("last_price"))
        if bid is None or ask is None or ask < bid:
            continue  # an empty or crossed book is no better than the stored quote
        timestamp = quote.get("timestamp") or quote.get("last_trade_time")
        output[idx] = replace(
            contracts[idx],
            bid=bid,
            ask=ask,
            last_price=last if last is not None else contracts[idx].last_price,
            snapshot_time=str(timestamp) if timestamp else contracts[idx].snapshot_time,
        )
        refreshed += 1
    return output, refreshed


def _best_price(quote: dict[str, Any], side: str) -> float | None:
    levels = (quote.get("depth") or {}).get(side) or []
    if not levels:
        return None
    return _positive((levels[0] or {}).get("price"))


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None
