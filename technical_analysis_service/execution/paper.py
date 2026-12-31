from __future__ import annotations


from dataclasses import dataclass
from datetime import date, datetime, time as dtime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.client_factory import get_database_client
from technical_analysis_service.data_manager.kite_client import KiteClient
from technical_analysis_service.analysis.cascade.global_index_features import (
    RISK_INDEXES,
    build_gap_gate_signal,
)
from technical_analysis_service.execution.cascade import compute_delta_adjusted_levels

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_FORCE_EXIT_TIME = dtime(15, 15)
# Strategies with a fixed exit: no target ratchet, and a forced exit at 15:10 IST even when the
# monitor's general end-of-day exit is switched off. BigDayStraddle legs have no target or stop at all.
FIXED_EXIT_STRATEGIES = frozenset({"StreakContinuationCall", "BigDayStraddle"})
FIXED_EXIT_TIME = dtime(15, 10)


@dataclass(frozen=True)
class LiveQuote:
    symbol: str
    last_price: float
    quote_time: datetime
    best_bid_price: float | None
    best_bid_quantity: int | None
    best_ask_price: float | None
    best_ask_quantity: int | None
    raw: dict[str, Any]


def prepare_paper_signals(
    trade_date: date,
    symbol: str = "NIFTY",
    model_version: str = "cascade_v1",
    variant_of: str | None = None,
) -> int:
    settings = get_settings()
    db = get_database_client(settings)
    db.connect()
    try:
        return db.prepare_paper_execution_signals(
            trade_date=trade_date,
            symbol=symbol,
            model_version=model_version,
            paper_platform="STOCKIE",
            variant_of=variant_of,
        )
    finally:
        db.close()


def _compute_global_gap_signal(
    conn,
    signal_trade_date: date,
    paper_trade_date: date,
) -> dict[str, Any]:
    """Compute cumulative global index gate signal for the holiday gap.

    Queries GlobalIndexOhlc for dates >= signal_trade_date and < paper_trade_date.
    Delegates to build_gap_gate_signal() which computes:
      - 12-index compound risk_off/risk_on gate (magnitude + breadth threshold)
      - 3-regional GlobalNoDisagree gate (put_agree/call_agree) — same logic
        as production cascade strategies

    Returns the build_gap_gate_signal dict plus dates_in_gap.
    Returns a neutral no-gap dict if signal_date >= paper_trade_date.
    """
    days_in_gap = (paper_trade_date - signal_trade_date).days
    no_gap: dict[str, Any] = {
        "us_mean": 0.0, "europe_mean": 0.0, "asia_mean": 0.0,
        "all_mean": 0.0, "breadth": 0.0,
        "risk_off": False, "risk_on": False,
        "put_agree": False, "call_agree": False,
        "indices": {}, "dates_covered": 0, "dates_in_gap": 0,
    }
    if signal_trade_date >= paper_trade_date:
        return no_gap

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT index_code, trade_date, close_price
            FROM "GlobalIndexOhlc"
            WHERE index_code = ANY(%s)
              AND trade_date >= %s
              AND trade_date < %s
              AND close_price IS NOT NULL
            ORDER BY index_code, trade_date
            """,
            (RISK_INDEXES, signal_trade_date, paper_trade_date),
        )
        rows = cur.fetchall()

    df = pd.DataFrame(rows, columns=["index_code", "trade_date", "close_price"]) if rows else pd.DataFrame()
    gate = build_gap_gate_signal(df)
    return {**gate, "dates_in_gap": days_in_gap}


def enter_due_paper_trades(
    trade_date: date,
    symbol: str = "NIFTY",
    model_version: str = "cascade_v1",
    slippage_pct: float = 0.0,
    max_stale_seconds: int = 300,
) -> dict[str, int]:
    settings = get_settings()
    db = get_database_client(settings)
    kite_client = KiteClient(settings)
    kite_client.authenticate()

    db.connect()
    opened = failed = 0
    try:
        signals = db.list_paper_execution_signals(
            trade_date=trade_date,
            statuses=("PLANNED",),
            symbol=symbol,
            model_version=model_version,
        )
        for signal in signals:
            signal_id = int(signal["id"])
            if (signal.get("strategy_leg") or "SINGLE") != "SINGLE":
                continue  # straddle legs are entered together by execution.straddle, never one by one

            try:
                quote = fetch_live_option_quote(
                    kite_client,
                    signal["option_symbol"],
                    max_stale_seconds=max_stale_seconds,
                )
                if signal.get("prediction_strategy") == "StreakContinuationCall":
                    quote_ist = quote.quote_time.astimezone(IST) if quote.quote_time.tzinfo else quote.quote_time.replace(tzinfo=IST)
                    scheduled_day = date.fromisoformat(str(signal["paper_trade_date"])[:10])
                    if quote_ist.date() != scheduled_day or not dtime(9,15) <= quote_ist.time() < dtime(15,10):
                        raise RuntimeError("StreakContinuationCall entry requires its scheduled session before 15:10 IST")
                underlying_quote = _fetch_live_underlying_quote(kite_client, symbol)
                underlying_price = _float_or_none(underlying_quote.get("last_price"))
                if underlying_price is None or underlying_price <= 0:
                    raise RuntimeError(
                        f"Invalid live underlying price for {symbol}: "
                        f"{underlying_quote.get('last_price')}"
                    )
                executable_ask = quote.best_ask_price or quote.last_price
                limit_price = executable_ask * (1 + slippage_pct)
                fill_price = limit_price
                raw_greeks = (
                    quote.raw.get("greeks")
                    if isinstance(quote.raw.get("greeks"), dict)
                    else {}
                )
                option_delta = (
                    _float_or_none(quote.raw.get("delta"))
                    or _float_or_none(raw_greeks.get("delta"))
                    or _float_or_none(signal.get("entry_option_delta"))
                )
                levels = compute_delta_adjusted_levels(
                    entry_price=fill_price,
                    underlying_price=underlying_price,
                    option_delta=option_delta,
                    target_pct=float(signal["target_1_pct"]),
                    stop_loss_pct=float(signal["stop_loss_pct"]),
                )
                from technical_analysis_service.common.config import (
                    get_paper_capital_per_trade_pct,
                    get_paper_trading_capital,
                )
                from technical_analysis_service.execution.position_sizing import size_long_option_position

                lot_size = int(signal.get("lot_size") or 1)
                lot_count, quantity = size_long_option_position(
                    entry_price=fill_price,
                    lot_size=lot_size,
                    trading_capital=get_paper_trading_capital(),
                    capital_per_trade_pct=get_paper_capital_per_trade_pct(),
                    size_multiplier=0.5 if signal.get("prediction_strategy") == "StreakContinuationCall" else 1.0,
                )
                db.set_paper_trade_quantity(signal_id, quantity)
                paper_order_id = db.insert_paper_order(
                    signal_id=signal_id,
                    order_role="ENTRY",
                    side="BUY",
                    quantity=quantity,
                    requested_price=limit_price,
                    filled_price=fill_price,
                    status="FILLED",
                    payload=json_safe(quote.raw),
                    quote_time=quote.quote_time,
                    order_type="LIMIT",
                )
                db.open_paper_trade(
                    signal_id=signal_id,
                    entry_price=fill_price,
                    entry_time=quote.quote_time,
                    underlying_price=levels.underlying_price,
                    option_delta=levels.option_delta,
                    target_price=levels.target_price,
                    stop_loss_price=levels.stop_loss_price,
                    payload=json_safe(quote.raw),
                )
                db.create_paper_oco_orders(
                    signal_id=signal_id,
                    quantity=quantity,
                    target_price=levels.target_price,
                    stop_loss_price=levels.stop_loss_price,
                )
                capture_paper_order_charges(
                    db=db,
                    kite_client=kite_client,
                    signal_id=signal_id,
                    paper_order_id=paper_order_id,
                    option_symbol=signal["option_symbol"],
                    side="BUY",
                    quantity=quantity,
                    fill_price=fill_price,
                )
                opened += 1
                print(
                    f"  [OPENED] {signal['option_symbol']} lots={lot_count} "
                    f"quantity={quantity} fill={fill_price:.2f} "
                    f"spot={levels.underlying_price:.2f} delta={levels.option_delta:.4f} "
                    f"target={levels.target_price:.2f} stop={levels.stop_loss_price:.2f}"
                )
            except Exception as exc:
                failed += 1
                message = str(exc)
                db.insert_paper_order(
                    signal_id=signal_id,
                    order_role="ENTRY",
                    side="BUY",
                    quantity=int(signal.get("quantity") or 1),
                    requested_price=_float_or_none(signal.get("planned_entry_price")),
                    filled_price=None,
                    status="FAILED",
                    payload={},
                    error_message=message,
                    order_type="LIMIT",
                )
                db.set_paper_execution_signal_status(signal_id, "FAILED", message)
                db.append_paper_trade_event(signal_id, "ENTRY_FAILED", message=message)

        skipped = len(signals) - opened - failed
    finally:
        db.close()

    return {
        "planned": len(signals),
        "opened": opened,
        "failed": failed,
        "skipped": skipped,
    }


_SPOT_QUOTE_KEYS = {
    "NIFTY": "NSE:NIFTY 50",
    "BANKNIFTY": "NSE:NIFTY BANK",
    "FINNIFTY": "NSE:NIFTY FIN SERVICE",
}


def _fetch_live_underlying_quote(kite_client: KiteClient, symbol: str) -> dict[str, Any]:
    key = _SPOT_QUOTE_KEYS.get(symbol.upper(), f"NSE:{symbol.upper()}")
    response = kite_client.kite.quote([key])
    raw = response.get(key) or {}
    ohlc = raw.get("ohlc") or {}
    return {
        "symbol": key,
        "last_price": raw.get("last_price"),
        "open": ohlc.get("open"),
        "timestamp": str(raw.get("timestamp") or ""),
    }




def monitor_open_paper_trades(
    trade_date: date | None = None,
    symbol: str = "NIFTY",
    model_version: str = "cascade_v1",
    slippage_pct: float = 0.0,
    max_stale_seconds: int = 300,
    force_eod_exit: bool = True,
    force_exit_time: dtime = DEFAULT_FORCE_EXIT_TIME,
) -> dict[str, int]:
    settings = get_settings()
    db = get_database_client(settings)
    kite_client = KiteClient(settings)
    kite_client.authenticate()

    db.connect()
    updated = closed = failed = cascaded = 0
    try:
        trades = db.list_open_paper_trades(
            trade_date=trade_date,
            symbol=symbol,
            model_version=model_version,
        )
        spot = _monitor_spot(kite_client, symbol) if trades else None
        for trade in trades:
            signal_id = int(trade["id"])
            try:
                quote = fetch_live_option_quote(
                    kite_client,
                    trade["option_symbol"],
                    max_stale_seconds=max_stale_seconds,
                )
                _save_quote(db, signal_id, trade["option_symbol"], quote, spot)
                entry_price = float(trade["entry_price"])
                lot_size = int(trade["lot_size"]) if trade.get("lot_size") else None
                executable_bid = quote.best_bid_price or quote.last_price
                db.update_paper_trade_mtm(
                    signal_id=signal_id,
                    current_price=executable_bid,
                    current_time=quote.quote_time,
                    entry_price=entry_price,
                    lot_size=lot_size,
                )
                updated += 1

                exit_reason = resolve_exit_reason(
                    trade,
                    executable_bid,
                )
                fixed_exit = trade.get("prediction_strategy") in FIXED_EXIT_STRATEGIES
                if exit_reason == "TARGET_HIT" and not fixed_exit:
                    quantity = int(trade.get("quantity") or lot_size or 1)
                    while True:
                        db.trigger_paper_oco_target(
                            signal_id=signal_id,
                            trigger_price=executable_bid,
                            quote_time=quote.quote_time,
                            payload=json_safe(quote.raw),
                        )
                        levels = db.ratchet_paper_trade_targets(
                            signal_id=signal_id,
                            ratchet_price=executable_bid,
                            ratchet_time=quote.quote_time,
                            trigger="TARGET",
                            payload=json_safe(quote.raw),
                        )
                        if levels is None:
                            raise RuntimeError(
                                f"Could not advance paper cascade for signal {signal_id}"
                            )
                        db.create_paper_oco_orders(
                            signal_id=signal_id,
                            quantity=quantity,
                            target_price=levels.target_price,
                            stop_loss_price=levels.stop_loss_price,
                        )
                        cascaded += 1
                        if executable_bid < levels.target_price:
                            break
                        trade["target_1_price"] = levels.target_price
                        trade["stop_loss_price"] = levels.stop_loss_price
                if (
                    exit_reason != "STOP_LOSS_HIT"
                    and (force_eod_exit or fixed_exit)
                    and should_force_eod_exit(
                        trade=trade,
                        quote_time=quote.quote_time,
                        force_exit_time=_trade_force_exit_time(trade, force_exit_time),
                    )
                ):
                    _exit_at_market(db, kite_client, trade, quote, "EOD_FORCE_EXIT", slippage_pct)
                    closed += 1
                elif exit_reason == "STOP_LOSS_HIT" or (fixed_exit and exit_reason == "TARGET_HIT"):
                    exit_price = executable_bid * (1 - slippage_pct)
                    quantity = int(trade.get("quantity") or lot_size or 1)
                    paper_order_id = db.fill_paper_oco_exit(
                        signal_id=signal_id,
                        triggered_role="TARGET" if exit_reason == "TARGET_HIT" else "STOP",
                        fill_price=exit_price,
                        quote_time=quote.quote_time,
                        payload=json_safe(quote.raw),
                    )
                    db.close_paper_trade(
                        signal_id=signal_id,
                        exit_price=exit_price,
                        exit_time=quote.quote_time,
                        exit_reason=exit_reason,
                        entry_price=entry_price,
                        lot_size=lot_size,
                        payload=json_safe(quote.raw),
                    )
                    capture_paper_order_charges(
                        db=db,
                        kite_client=kite_client,
                        signal_id=signal_id,
                        paper_order_id=paper_order_id,
                        option_symbol=trade["option_symbol"],
                        side="SELL",
                        quantity=quantity,
                        fill_price=exit_price,
                    )
                    closed += 1
            except Exception as exc:
                failed += 1
                db.append_paper_trade_event(
                    signal_id,
                    "MONITOR_FAILED",
                    message=str(exc),
                )
    finally:
        db.close()

    return {
        "open": len(trades),
        "updated": updated,
        "cascaded": cascaded,
        "closed": closed,
        "failed": failed,
    }


USER_FORCE_EXIT = "USER_FORCE_EXIT"


def _exit_at_market(db, kite_client: KiteClient, trade: dict, quote: LiveQuote, exit_reason: str,
                    slippage_pct: float = 0.0) -> float:
    """Sell the whole position at the live bid: a filled market exit, the open target/stop orders cancelled,
    the trade closed with exit_reason and its charges captured. Returns the exit price."""
    signal_id = int(trade["id"])
    entry_price = float(trade["entry_price"])
    lot_size = int(trade["lot_size"]) if trade.get("lot_size") else None
    exit_price = (quote.best_bid_price or quote.last_price) * (1 - slippage_pct)
    quantity = int(trade.get("quantity") or lot_size or 1)
    paper_order_id = db.insert_paper_order(
        signal_id=signal_id,
        order_role="EXIT",
        side="SELL",
        quantity=quantity,
        requested_price=exit_price,
        filled_price=exit_price,
        status="FILLED",
        payload=json_safe(quote.raw),
        quote_time=quote.quote_time,
        order_type="MARKET",
    )
    if hasattr(db, "cancel_open_paper_oco_orders"):
        db.cancel_open_paper_oco_orders(signal_id)
    db.close_paper_trade(
        signal_id=signal_id,
        exit_price=exit_price,
        exit_time=quote.quote_time,
        exit_reason=exit_reason,
        entry_price=entry_price,
        lot_size=lot_size,
        payload=json_safe(quote.raw),
    )
    capture_paper_order_charges(
        db=db,
        kite_client=kite_client,
        signal_id=signal_id,
        paper_order_id=paper_order_id,
        option_symbol=trade["option_symbol"],
        side="SELL",
        quantity=quantity,
        fill_price=exit_price,
    )
    return exit_price


def user_force_exit_day(trade_date: date, max_stale_seconds: int = 300) -> dict[str, Any]:
    """Close every open paper trade of trade_date now, together, at live bids (exit reason USER_FORCE_EXIT).

    All of the day's trades go: both straddle legs, production and the option-filter variant, so no trade is
    left running on its own. A live quote is read for every trade first; if any quote fails, none is closed.
    Each exit is a filled market order with the open target/stop orders cancelled, the trade closed at its
    bid (P&L from it) and its charges captured, as at the 15:15 exit.

    Returns {"closed": [{"option", "exit_price"}], "failed": [{"option", "error"}], "reason"}; nothing open
    gives an empty list and a reason."""
    settings = get_settings()
    db = get_database_client(settings)
    db.connect()
    try:
        trades = db.list_open_paper_trades_on(trade_date)
        if not trades:
            return {"closed": [], "reason": "No open trade on this date."}
        kite_client = KiteClient(settings)
        kite_client.authenticate()
        quotes = [fetch_live_option_quote(kite_client, t["option_symbol"], max_stale_seconds=max_stale_seconds)
                  for t in trades]  # all or nothing: a failed quote raises before any exit
        spot = _monitor_spot(kite_client, trades[0]["symbol"])
        closed, failed = [], []
        for trade, quote in zip(trades, quotes):  # one failing exit does not stop the others
            try:
                _save_quote(db, int(trade["id"]), trade["option_symbol"], quote, spot)
                exit_price = _exit_at_market(db, kite_client, trade, quote, USER_FORCE_EXIT)
                closed.append({"option": trade["option_symbol"], "exit_price": exit_price})
            except Exception as exc:
                try:
                    db.conn.rollback()
                except Exception:
                    pass
                failed.append({"option": trade["option_symbol"], "error": str(exc)})
        return {"closed": closed, "failed": failed, "reason": ""}
    finally:
        db.close()


def _monitor_spot(kite_client: KiteClient, symbol: str) -> float | None:
    """NIFTY at this monitor run, stored next to each option quote. Never fails the monitor."""
    try:
        return _float_or_none(_fetch_live_underlying_quote(kite_client, symbol).get("last_price"))
    except Exception as exc:  # noqa: BLE001
        print(f"WARN underlying quote for the quote log failed: {exc}")
        return None


def _save_quote(db, signal_id: int, option_symbol: str, quote: LiveQuote, spot: float | None) -> None:
    """Keep the quote in PaperTradeQuote. A failure here is logged and never stops the monitor."""
    try:
        db.record_paper_trade_quote(signal_id, option_symbol, quote, spot)
    except Exception as exc:  # noqa: BLE001
        try:
            db.conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        print(f"WARN paper quote not saved for signal {signal_id}: {exc}")


def fetch_live_option_quote(
    kite_client: KiteClient,
    tradingsymbol: str,
    max_stale_seconds: int = 300,
) -> LiveQuote:
    kite_symbol = f"NFO:{tradingsymbol}"
    response = kite_client.fetch_quote_bulk([kite_symbol])
    quote = response.get(kite_symbol)
    if not quote:
        raise RuntimeError(f"No Kite quote returned for {kite_symbol}")

    last_price = _float_or_none(quote.get("last_price"))
    if last_price is None or last_price <= 0:
        raise RuntimeError(f"Invalid last_price for {kite_symbol}: {quote.get('last_price')}")

    quote_time = quote.get("timestamp") or quote.get("last_trade_time") or datetime.now(IST)
    if isinstance(quote_time, str):
        quote_time = datetime.fromisoformat(quote_time)
    if quote_time.tzinfo is None:
        quote_time = quote_time.replace(tzinfo=IST)
    quote_time = quote_time.astimezone(IST)

    age = (datetime.now(IST) - quote_time).total_seconds()
    if age > max_stale_seconds:
        raise RuntimeError(
            f"Stale quote for {kite_symbol}: quote_time={quote_time.isoformat()} age={age:.0f}s"
        )

    depth = quote.get("depth") if isinstance(quote.get("depth"), dict) else {}
    bids = depth.get("buy") if isinstance(depth.get("buy"), list) else []
    asks = depth.get("sell") if isinstance(depth.get("sell"), list) else []
    best_bid = bids[0] if bids and isinstance(bids[0], dict) else {}
    best_ask = asks[0] if asks and isinstance(asks[0], dict) else {}

    return LiveQuote(
        symbol=kite_symbol,
        last_price=last_price,
        quote_time=quote_time,
        best_bid_price=_float_or_none(best_bid.get("price")),
        best_bid_quantity=_int_or_none(best_bid.get("quantity")),
        best_ask_price=_float_or_none(best_ask.get("price")),
        best_ask_quantity=_int_or_none(best_ask.get("quantity")),
        raw=quote,
    )


def capture_paper_order_charges(
    db,
    kite_client: KiteClient,
    signal_id: int,
    paper_order_id: int,
    option_symbol: str,
    side: str,
    quantity: int,
    fill_price: float,
) -> None:
    """Calculate and persist Kite charges without making paper execution fail."""
    order = {
        "order_id": f"paper-{paper_order_id}",
        "exchange": "NFO",
        "tradingsymbol": option_symbol,
        "transaction_type": side,
        "variety": "regular",
        "product": "NRML",
        "order_type": "MARKET",
        "quantity": int(quantity),
        "average_price": float(fill_price),
    }
    try:
        results = kite_client.calculate_order_charges([order])
        if not results:
            raise RuntimeError("Kite charges/orders returned no result")
        db.update_paper_order_charges(paper_order_id, charge_result=json_safe(results[0]))
    except Exception as exc:
        try:
            db.update_paper_order_charges(paper_order_id, error_message=str(exc))
        except Exception as persist_exc:
            print(f"  [CHARGES_FAILED] order={paper_order_id}: {exc}; persist failed: {persist_exc}")
        else:
            print(f"  [CHARGES_FAILED] order={paper_order_id}: {exc}")
    finally:
        try:
            db.refresh_paper_trade_costs(signal_id)
        except Exception as exc:
            print(f"  [NET_PNL_REFRESH_FAILED] signal={signal_id}: {exc}")


def resolve_exit_reason(
    trade: dict,
    price: float,
) -> str | None:
    target_1 = _float_or_none(trade.get("target_1_price"))
    stop_loss = _float_or_none(trade.get("stop_loss_price"))

    if stop_loss is not None and price <= stop_loss:
        return "STOP_LOSS_HIT"
    if target_1 is not None and price >= target_1:
        return "TARGET_HIT"
    return None


def should_force_eod_exit(
    trade: dict,
    quote_time: datetime,
    force_exit_time: dtime = DEFAULT_FORCE_EXIT_TIME,
) -> bool:
    paper_trade_date = trade.get("paper_trade_date")
    if isinstance(paper_trade_date, datetime):
        paper_trade_date = paper_trade_date.date()
    elif isinstance(paper_trade_date, str):
        paper_trade_date = date.fromisoformat(paper_trade_date[:10])
    if not isinstance(paper_trade_date, date):
        return False

    quote_time_ist = quote_time.astimezone(IST) if quote_time.tzinfo else quote_time.replace(tzinfo=IST)
    if quote_time_ist.date() > paper_trade_date:
        return True
    return quote_time_ist.date() == paper_trade_date and quote_time_ist.time() >= force_exit_time


def _trade_force_exit_time(trade: dict, default: dtime) -> dtime:
    if trade.get("prediction_strategy") in FIXED_EXIT_STRATEGIES:
        return FIXED_EXIT_TIME
    raw = trade.get("force_exit_time")
    if isinstance(raw, dtime):
        return raw
    if isinstance(raw, str) and raw:
        return dtime.fromisoformat(raw)
    return default


def _float_or_none(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_or_none(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [json_safe(v) for v in value]
    if isinstance(value, tuple):
        return [json_safe(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value
