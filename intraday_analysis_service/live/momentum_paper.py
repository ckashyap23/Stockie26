"""IntradayMomentum paper trade: three steps a day.

    python -m intraday_analysis_service.live.momentum_paper --step plan    # 09:46
    python -m intraday_analysis_service.live.momentum_paper --step enter   # 14:45
    python -m intraday_analysis_service.live.momentum_paper --step exit    # 15:15

plan   Reads the day's daily prediction and the first six 5-minute candles (09:15-09:40), and writes
       the day's row whatever the outcome. The day is PLANNED only when:
         - the daily prediction is NO_POSITION,
         - it is not a big-day straddle day (the BigDayFlag is scored and set), so the strategy trades
           only on days with no daily trade at all, which limits the day's exposure,
         - it is not a NIFTY option expiry day,
         - |morning move| >= 0.25%, where morning move = close of the 09:40 candle / previous official close - 1.
       Direction: CALL if the morning move is up, PUT if down.
enter  At 14:45 (window to 14:55): if NIFTY is still beyond today's open in the planned direction (above it
       for a CALL, below it for a PUT), buys the at-the-money CALL or PUT of the nearest expiry
       after today, at the live ask: as many lots as INTRADAY_CAPITAL_PCT of PAPER_TRADING_CAPITAL
       buys at that ask. Both are read from the environment and required: missing, the entry fails
       (status unchanged, exit code 1) before any quote is read. Otherwise the morning move has reversed and the day is recorded as
       SKIPPED_REVERSED with the 14:45 spot.
exit   At 15:15 (forced, no target or stop): sells at the live bid and records NIFTY and option returns,
       then the round trip's charges and net P&L (see live/charges.py).
charges  Records the charges and net P&L of a CLOSED day whose charges are missing or failed: a retry
       after a failed charge calculation, or a backfill (--date) for days closed before charges existed.

Each step is idempotent: it acts only on the status the previous step left, so a retried task is safe.
A failed entry or exit leaves the status unchanged and exits with code 1, so the scheduler retries.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import date, datetime, time

import pandas as pd

from intraday_analysis_service.config import momentum_capital_pct, paper_capital
from intraday_analysis_service.live.charges import charge_fields, round_trip_orders
from intraday_analysis_service.live.market import IST, KiteMarket
from intraday_analysis_service.live.store import Store

STRATEGY = "IntradayMomentum"
THRESHOLD_PCT = 0.25
STRIKE_STEP = 50
MORNING_CANDLES = 6                      # 09:15 .. 09:40, complete at 09:45
PLAN_FROM = time(9, 45, 30)
ENTRY_WINDOW = (time(14, 45), time(14, 55))
EXIT_AT = time(15, 15)


@dataclass(frozen=True)
class MorningRead:
    day_open: float
    price_0945: float
    move_pct: float | None
    range_pct: float


def morning_read(candles: pd.DataFrame, prev_close: float | None) -> MorningRead | None:
    if len(candles) != MORNING_CANDLES or candles["time"].iloc[0] != time(9, 15):
        return None
    day_open = float(candles["open"].iloc[0])
    price = float(candles["close"].iloc[-1])
    move = 100 * (price / prev_close - 1) if prev_close else None
    rng = 100 * (float(candles["high"].max()) - float(candles["low"].min())) / day_open
    return MorningRead(day_open, price, move, rng)


def decide(prediction: str | None, is_expiry: bool, move_pct: float | None,
           threshold: float = THRESHOLD_PCT, straddle_day: bool = False) -> tuple[str, str | None, str]:
    """(status, direction, reason). straddle_day: the big-day flag is set, so the daily straddle trades."""
    if prediction is None:
        return "SKIPPED_NO_PREDICTION", None, "no daily prediction for today"
    if prediction != "NO_POSITION":
        return "SKIPPED_PREDICTION", None, f"daily prediction is {prediction}"
    if straddle_day:
        return "SKIPPED_STRADDLE", None, "big-day flag set: the daily straddle trades today"
    if is_expiry:
        return "SKIPPED_EXPIRY", None, "NIFTY option expiry day"
    if move_pct is None:
        return "NO_DATA", None, "previous close missing"
    if abs(move_pct) < threshold:
        return "SKIPPED_SMALL_MOVE", None, f"|morning move| {abs(move_pct):.3f}% < {threshold}%"
    side = "CALL" if move_pct > 0 else "PUT"
    return "PLANNED", side, f"morning move {move_pct:+.3f}%"


def still_holds(direction: str, day_open: float | None, spot: float) -> bool:
    """The morning move still holds at entry: NIFTY above today's open for a CALL, below it for a PUT.
    A row planned without a day open (none so far) is not filtered."""
    if day_open is None:
        return True
    return spot > float(day_open) if direction == "CALL" else spot < float(day_open)


def atm_strike(spot: float) -> float:
    return float(round(spot / STRIKE_STEP) * STRIKE_STEP)


def is_expiry_day(instruments: list[dict], day: date) -> bool:
    return any(i["expiry"] == day for i in instruments)


def pick_option(instruments: list[dict], day: date, strike: float, side: str) -> dict | None:
    kind = "CE" if side == "CALL" else "PE"
    rows = [i for i in instruments if i["expiry"] > day and i["instrument_type"] == kind
            and abs(float(i["strike"]) - strike) < 1e-6]
    return min(rows, key=lambda i: i["expiry"]) if rows else None


# --- steps ----------------------------------------------------------------------------------------

def plan(store: Store, market: KiteMarket, day: date, now: datetime) -> dict:
    row = store.get(STRATEGY, day)
    if row and row["status"] not in ("NO_DATA", "FAILED"):
        return dict(step="plan", status=row["status"], note="already planned")
    if day == now.date() and now.time() < PLAN_FROM:
        return dict(step="plan", status="WAIT", note=f"run after {PLAN_FROM}")

    instruments = store.option_instruments(day)
    if not instruments:
        store.save(STRATEGY, day, status="FAILED", reason="no option instruments to check expiry")
        return dict(step="plan", status="FAILED", reason="no option instruments")
    prediction = store.prediction(day)
    expiry = is_expiry_day(instruments, day)
    prev_close = store.prev_close(day)
    read = morning_read(market.candles_5m(day, time(9, 45)), prev_close)
    flagged = store.bigday_flagged(day)
    fields = dict(prediction=prediction, is_expiry_day=expiry, bigday_flagged=flagged,
                  prev_close=prev_close, threshold_pct=THRESHOLD_PCT)
    if read is None:
        store.save(STRATEGY, day, status="NO_DATA", reason="morning 5-minute candles incomplete", **fields)
        return dict(step="plan", status="NO_DATA")
    status, side, reason = decide(prediction, expiry, read.move_pct, straddle_day=flagged is True)
    store.save(STRATEGY, day, status=status, reason=reason, direction=side, day_open=read.day_open,
               price_0945=read.price_0945, morning_move_pct=read.move_pct, range_30m_pct=read.range_pct, **fields)
    return dict(step="plan", status=status, direction=side, morning_move_pct=read.move_pct, reason=reason)


def enter(store: Store, market: KiteMarket, day: date, now: datetime) -> dict:
    row = store.get(STRATEGY, day)
    if not row or row["status"] != "PLANNED":
        return dict(step="enter", status=row["status"] if row else None, note="nothing to enter")
    if now.time() < ENTRY_WINDOW[0]:
        return dict(step="enter", status="WAIT", note=f"entry opens at {ENTRY_WINDOW[0]}")
    if now.time() > ENTRY_WINDOW[1]:
        store.save(STRATEGY, day, status="FAILED", reason=f"entry window missed (ran at {now:%H:%M:%S})")
        return dict(step="enter", status="FAILED", reason="entry window missed")

    budget = paper_capital() * momentum_capital_pct()  # required settings: fail before touching the market
    spot = market.spot()
    if not still_holds(row["direction"], row.get("day_open"), spot.last):
        side = "below" if row["direction"] == "CALL" else "above"
        reason = (f"morning move reversed: at {now:%H:%M} NIFTY {spot.last:.2f} is {side} or at "
                  f"today's open {float(row['day_open']):.2f}")
        store.save(STRATEGY, day, status="SKIPPED_REVERSED", reason=reason, entry_spot=spot.last,
                   details=dict(row.get("details") or {}, reversal_check_time=now.isoformat()))
        return dict(step="enter", status="SKIPPED_REVERSED", spot=spot.last, reason=reason)
    option = pick_option(store.option_instruments(day), day, atm_strike(spot.last), row["direction"])
    if option is None:
        raise RuntimeError(f"no {row['direction']} option at strike {atm_strike(spot.last)}")
    q = market.quote(f"NFO:{option['tradingsymbol']}")
    price = q.ask or q.last
    lot = int(option["lot_size"])
    lots = lots_for(budget, price, lot)
    if lots < 1:
        reason = f"capital {budget:,.0f} cannot buy one lot of {option['tradingsymbol']} at {price:.2f}"
        store.save(STRATEGY, day, status="FAILED", reason=reason)
        return dict(step="enter", status="FAILED", reason=reason)
    store.save(STRATEGY, day, status="OPEN", reason=None, option_symbol=option["tradingsymbol"],
               option_type=option["instrument_type"], strike=float(option["strike"]), expiry=option["expiry"],
               lot_size=lot, quantity=lots * lot, entry_time=now, entry_spot=spot.last, entry_bid=q.bid,
               entry_ask=q.ask, entry_price=price,
               details=dict(entry_quote_time=q.time.isoformat(), entry_price_source="ask" if q.ask else "last",
                            capital_budget=budget, lots=lots))
    return dict(step="enter", status="OPEN", option=option["tradingsymbol"], price=price, spot=spot.last)


def lots_for(budget: float, price: float, lot_size: int) -> int:
    """Whole lots the budget buys at price (premium only), never more than the budget."""
    return int(budget // (float(price) * int(lot_size))) if price > 0 and lot_size > 0 else 0


def exit_trade(store: Store, market: KiteMarket, day: date, now: datetime) -> dict:
    row = store.get(STRATEGY, day)
    if not row or row["status"] != "OPEN":
        return dict(step="exit", status=row["status"] if row else None, note="nothing open")
    if now.time() < EXIT_AT:
        return dict(step="exit", status="WAIT", note=f"exit at {EXIT_AT}")

    spot = market.spot()
    q = market.quote(f"NFO:{row['option_symbol']}")
    price = q.bid or q.last
    sign = 1 if row["direction"] == "CALL" else -1
    entry_price, entry_spot = float(row["entry_price"]), float(row["entry_spot"])
    details = dict(row.get("details") or {}, exit_quote_time=q.time.isoformat(),
                   exit_price_source="bid" if q.bid else "last")
    gross = (price - entry_price) * int(row["quantity"])
    store.save(STRATEGY, day, status="CLOSED", exit_time=now, exit_spot=spot.last, exit_bid=q.bid,
               exit_ask=q.ask, exit_price=price,
               spot_return_pct=100 * sign * (spot.last / entry_spot - 1),
               option_return_pct=100 * (price / entry_price - 1),
               pnl=gross, details=details)
    costs = record_charges(store, market, day)
    return dict(step="exit", status="CLOSED", price=price, pnl=gross, **costs)


def record_charges(store: Store, market: KiteMarket, day: date) -> dict:
    """Charges and net P&L of the day's closed trade. A failure is recorded on the row (charges_status
    FAILED) and never undoes the exit; the charges step can retry it."""
    row = store.get(STRATEGY, day)
    try:
        fields = charge_fields(row, market.contract_notes(round_trip_orders(row)))
    except Exception as exc:  # noqa: BLE001 - recorded on the row; the trade itself is closed
        store.save(STRATEGY, day, charges_status="FAILED", charges_error=str(exc)[:500])
        return dict(charges_status="FAILED", charges_error=str(exc))
    store.save(STRATEGY, day, **fields)
    return dict(charges_status="CALCULATED", total_charges=fields["total_charges"], net_pnl=fields["net_pnl"])


def charges(store: Store, market: KiteMarket, day: date, now: datetime) -> dict:
    row = store.get(STRATEGY, day)
    if not row or row["status"] != "CLOSED":
        return dict(step="charges", status=row["status"] if row else None, note="no closed trade")
    if row.get("charges_status") == "CALCULATED":
        return dict(step="charges", status="CLOSED", note="charges already recorded",
                    total_charges=row.get("total_charges"), net_pnl=row.get("net_pnl"))
    return dict(step="charges", status="CLOSED", **record_charges(store, market, day))


STEPS = {"plan": plan, "enter": enter, "exit": exit_trade, "charges": charges}


def run_step(step: str, day: date | None = None) -> tuple[dict, bool]:
    """Run one step against the live database and Kite. Returns (result, ok); ok is False on an error,
    in which case the row keeps its status (so a retry can act) and the error is recorded as its reason."""
    from intraday_analysis_service.config import load_environment
    from intraday_analysis_service.data import connect

    now = datetime.now(IST)
    day = day or now.date()
    if step not in ("plan", "charges") and day != now.date():
        raise ValueError("a past date is only allowed for the plan and charges steps")
    if day.weekday() >= 5:
        return dict(step=step, status="SKIPPED", reason="weekend"), True

    load_environment()
    conn = connect(readonly=False)
    try:
        store = Store(conn)
        store.ensure_table()
        try:
            return STEPS[step](store, KiteMarket.connect(conn), day, now), True
        except Exception as exc:  # noqa: BLE001 - recorded on the row and reported to the caller
            first_write = {} if store.get(STRATEGY, day) else {"status": "FAILED"}
            store.save(STRATEGY, day, reason=f"{step} failed: {exc}"[:500], **first_write)
            return dict(step=step, status="ERROR", error=str(exc)), False
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--step", choices=sorted(STEPS), required=True)
    p.add_argument("--date", type=date.fromisoformat, help="trade date (plan and charges only; default today)")
    args = p.parse_args(argv)
    result, ok = run_step(args.step, args.date)
    print(json.dumps(result, default=str))
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()