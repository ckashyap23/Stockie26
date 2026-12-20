"""BigDayStraddle paper strategy.

Two hooks in the existing morning jobs:
  * the prediction job (~09:24 IST) calls analysis.bigday.flag.record_bigday_flag() after writing NiftyPrediction, so the
    big-day flag for trade day D is stored in BigDayFlag every trading day, next to the prediction.
    The prediction itself is unchanged (CALL / PUT / NO_POSITION).
  * the paper entry job (~09:27 IST) calls enter_flagged_straddle(). It looks up the day's prediction and
    flag; when the prediction is NO_POSITION and the flag is set, it buys one at-the-money NIFTY straddle:
    a CALL and a PUT with the same strike (spot rounded to the nearest 50) and the nearest expiry after D
    (never same-day expiry).

Both legs are bought together with the same number of lots, sized on their combined premium so the
straddle uses the same capital as one ordinary paper trade. The legs are ordinary paper signals of the
same model version, tagged prediction_strategy = BigDayStraddle and strategy_leg = CALL / PUT, so the
existing monitor and report handle them. There is no target or stop on either leg: a per-leg stop would
always close the losing side and leave a one-way bet. The monitor closes both legs at 15:10 IST, the end
of the window the flag was fitted on, and marks them to market every 5 minutes until then.

If either leg cannot be priced, neither is bought.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime
from typing import Any

from technical_analysis_service.analysis.bigday.flag import load_model, wants_straddle
from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.client_factory import get_database_client
from technical_analysis_service.data_manager.kite_client import KiteClient
from technical_analysis_service.execution.paper import (
    IST,
    _fetch_live_underlying_quote,
    _float_or_none,
    capture_paper_order_charges,
    fetch_live_option_quote,
    json_safe,
)
from technical_analysis_service.execution.position_sizing import size_long_option_position

STRATEGY = "BigDayStraddle"
STRIKE_STEP = 50
ENTRY_WINDOW = (dtime(9, 20), dtime(10, 30))


def atm_strike(spot: float, step: int = STRIKE_STEP) -> float:
    return float(round(spot / step) * step)


def pick_straddle_legs(instruments: list[dict], trade_date: date, strike: float) -> dict[str, dict] | None:
    """Nearest expiry strictly after trade_date that lists both a CE and a PE at the strike."""
    by_expiry: dict[date, dict[str, dict]] = {}
    for row in instruments:
        if float(row["strike"]) != strike or row["expiry"] <= trade_date:
            continue
        by_expiry.setdefault(row["expiry"], {})[row["instrument_type"]] = row
    for expiry in sorted(by_expiry):
        legs = by_expiry[expiry]
        if "CE" in legs and "PE" in legs:
            return {"CALL": legs["CE"], "PUT": legs["PE"]}
    return None


# ── paper entry hook (the flag itself is recorded by the prediction job: flag.record_bigday_flag) ──

def enter_flagged_straddle(
    trade_date: date,
    symbol: str = "NIFTY",
    model_version: str = "cascade_v1",
    max_stale_seconds: int = 300,
) -> dict[str, Any]:
    """Buy the straddle when today's prediction is NO_POSITION and today's flag is set."""
    settings = get_settings()
    db = get_database_client(settings)
    db.connect()
    try:
        prediction = db.get_daily_prediction_for_trade_date(trade_date, symbol, model_version)
        flag = db.get_bigday_flag(trade_date, load_model()["flag_version"], symbol)
        effective = prediction.get("effective_prediction") if prediction else None
        context = {"prediction": effective, "flagged": flag.get("flagged") if flag else None,
                   "flag_status": flag.get("status") if flag else "NOT_SCORED"}
        if prediction is None or not wants_straddle(effective, flag):
            return {"status": "skipped", **context}
        return {**context, **enter_straddle(db, settings, trade_date, prediction, symbol, model_version,
                                            max_stale_seconds)}
    finally:
        db.close()


def enter_straddle(db, settings, trade_date: date, prediction: dict, symbol: str,
                   model_version: str = "cascade_v1", max_stale_seconds: int = 300,
                   now: datetime | None = None, kite=None) -> dict[str, Any]:
    now = (now or datetime.now(IST)).astimezone(IST)
    if now.date() != trade_date or not ENTRY_WINDOW[0] <= now.time() <= ENTRY_WINDOW[1]:
        return {"status": "skipped", "reason": f"entry only on {trade_date} between "
                f"{ENTRY_WINDOW[0]:%H:%M} and {ENTRY_WINDOW[1]:%H:%M} IST (now {now:%Y-%m-%d %H:%M})"}

    if kite is None:
        kite = KiteClient(settings)
        kite.authenticate()
    spot = _float_or_none(_fetch_live_underlying_quote(kite, symbol).get("last_price"))
    if spot is None or spot <= 0:
        return {"status": "failed", "reason": "no live underlying price"}
    strike = atm_strike(spot)
    legs = pick_straddle_legs(_load_instruments(db.conn, symbol, trade_date, strike), trade_date, strike)
    if legs is None:
        return {"status": "failed", "reason": f"no CE+PE pair at strike {strike:.0f} after {trade_date}"}

    signal_ids: dict[str, int] = {}
    for leg_name, inst in legs.items():
        signal_id, status = db.insert_straddle_leg_signal({
            "symbol": symbol, "model_version": model_version,
            "signal_trade_date": prediction["signal_date"], "paper_trade_date": trade_date,
            "paper_platform": "STOCKIE", "direction": "STRADDLE", "selected_strategy": "LONG_STRADDLE",
            "prediction_strategy": STRATEGY, "strategy_leg": leg_name,
            "option_symbol": inst["tradingsymbol"], "option_token": int(inst["instrument_token"]),
            "option_type": inst["instrument_type"], "quantity": int(inst["lot_size"]),
            "lot_size": int(inst["lot_size"]), "planned_entry_price": None,
            "source_selection_trade_date": prediction["signal_date"],
            "source_final_prediction": prediction.get("effective_prediction"),
            "signal_day_close_1515": prediction.get("close_1515"),
        })
        if status != "PLANNED":
            return {"status": "skipped", "reason": f"{leg_name} leg already {status} for {trade_date}"}
        signal_ids[leg_name] = signal_id

    try:
        quotes = {leg: fetch_live_option_quote(kite, legs[leg]["tradingsymbol"], max_stale_seconds)
                  for leg in legs}
        asks = {leg: q.best_ask_price or q.last_price for leg, q in quotes.items()}
        from technical_analysis_service.common.config import (
            get_paper_capital_per_trade_pct,
            get_paper_trading_capital,
        )
        lots, quantity = size_long_option_position(
            entry_price=asks["CALL"] + asks["PUT"], lot_size=int(legs["CALL"]["lot_size"]),
            trading_capital=get_paper_trading_capital(),
            capital_per_trade_pct=get_paper_capital_per_trade_pct(),
        )
    except Exception as exc:  # neither leg is bought if either cannot be priced or funded
        message = f"Straddle not entered: {exc}"
        for signal_id in signal_ids.values():
            db.set_paper_execution_signal_status(signal_id, "FAILED", message)
            db.append_paper_trade_event(signal_id, "ENTRY_FAILED", message=message)
        return {"status": "failed", "reason": message}

    opened = {}
    for leg, signal_id in signal_ids.items():
        quote, fill = quotes[leg], asks[leg]
        raw_greeks = quote.raw.get("greeks") if isinstance(quote.raw.get("greeks"), dict) else {}
        db.set_paper_trade_quantity(signal_id, quantity)
        order_id = db.insert_paper_order(
            signal_id=signal_id, order_role="ENTRY", side="BUY", quantity=quantity,
            requested_price=fill, filled_price=fill, status="FILLED", payload=json_safe(quote.raw),
            quote_time=quote.quote_time, order_type="LIMIT",
        )
        db.open_paper_trade(
            signal_id=signal_id, entry_price=fill, entry_time=quote.quote_time, underlying_price=spot,
            option_delta=_float_or_none(quote.raw.get("delta")) or _float_or_none(raw_greeks.get("delta")),
            target_price=None, stop_loss_price=None, payload=json_safe(quote.raw),
        )
        capture_paper_order_charges(
            db=db, kite_client=kite, signal_id=signal_id, paper_order_id=order_id,
            option_symbol=legs[leg]["tradingsymbol"], side="BUY", quantity=quantity, fill_price=fill,
        )
        opened[leg] = {"symbol": legs[leg]["tradingsymbol"], "fill": fill}
    return {"status": "opened", "spot": spot, "strike": strike, "expiry": str(legs["CALL"]["expiry"]),
            "lots": lots, "quantity": quantity, "combined_premium": asks["CALL"] + asks["PUT"], "legs": opened}


def _load_instruments(conn, symbol: str, trade_date: date, strike: float) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT instrument_token, tradingsymbol, strike, expiry, instrument_type, lot_size
            FROM "OptionInstrument"
            WHERE underlying = %s
              AND fetch_date = (SELECT MAX(fetch_date) FROM "OptionInstrument" WHERE underlying = %s)
              AND expiry > %s AND strike = %s AND instrument_type IN ('CE', 'PE')
            """,
            (symbol, symbol, trade_date, strike),
        )
        cols = ("instrument_token", "tradingsymbol", "strike", "expiry", "instrument_type", "lot_size")
        return [dict(zip(cols, r)) for r in cur.fetchall()]
