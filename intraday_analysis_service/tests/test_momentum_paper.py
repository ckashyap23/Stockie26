from __future__ import annotations

from datetime import date, datetime, time

import pandas as pd
import pytest

from intraday_analysis_service.live import momentum_paper as mp
from intraday_analysis_service.live.market import IST, Quote

DAY = date(2026, 12, 21)   # a Monday; weekly expiry is the next day in these fixtures



@pytest.fixture(autouse=True)
def _capital_settings(monkeypatch):
    """The entry needs both capital settings from the environment; tests that check them override these."""
    monkeypatch.setenv("PAPER_TRADING_CAPITAL", "1000000")
    monkeypatch.setenv("INTRADAY_CAPITAL_PCT", "0.5")

def candles(prices=None):
    prices = prices or [26000, 25990, 25970, 25960, 25950, 25930]
    times = [time(9, 15 + 5 * i) if 15 + 5 * i < 60 else time(10, 15 + 5 * i - 60) for i in range(6)]
    return pd.DataFrame(dict(time=times, open=[26010] + prices[:-1], high=[p + 15 for p in prices],
                             low=[p - 15 for p in prices], close=prices))


def instruments(expiry=date(2026, 12, 22)):
    return [dict(tradingsymbol=f"NIFTY26D22{k}{t}", strike=float(k), expiry=expiry, instrument_type=t, lot_size=65)
            for k in (25900, 25950, 26000) for t in ("CE", "PE")]


class FakeStore:
    def __init__(self, prediction="NO_POSITION", prev_close=26100.0, insts=None, row=None, flagged=False):
        self._prediction, self._prev, self._insts = prediction, prev_close, insts if insts is not None else instruments()
        self._flagged = flagged
        self.row = row

    def get(self, strategy, day):
        return dict(self.row) if self.row else None

    def save(self, strategy, day, **fields):
        self.row = {**(self.row or {}), **fields}

    def prediction(self, day):
        return self._prediction

    def prev_close(self, day):
        return self._prev

    def option_instruments(self, day):
        return self._insts

    def bigday_flagged(self, day):
        return self._flagged


class FakeMarket:
    def __init__(self, morning=None, spot=25930.0, bid=100.0, ask=101.0):
        self.morning = morning if morning is not None else candles()
        self.spot_price, self.bid, self.ask = spot, bid, ask
        self.quoted = []
        self.charged = []
        self.charges_error = None

    def contract_notes(self, orders):
        if self.charges_error:
            raise RuntimeError(self.charges_error)
        self.charged.append(orders)
        return [{"charges": {"total": 20.0 + (o["average_price"] * o["quantity"] * 0.001 if o["transaction_type"] == "SELL" else 1.0),
                             "brokerage": 20.0, "gst": {"total": 3.6}}} for o in orders]

    def candles_5m(self, day, until):
        return self.morning

    def spot(self):
        return Quote("NSE:NIFTY 50", self.spot_price, None, None, datetime.now(IST))

    def quote(self, symbol):
        self.quoted.append(symbol)
        return Quote(symbol, (self.bid + self.ask) / 2, self.bid, self.ask, datetime.now(IST))


def at(h, m, s=0):
    return datetime.combine(DAY, time(h, m, s), tzinfo=IST)


# --- decision -------------------------------------------------------------------------------------

@pytest.mark.parametrize("prediction,expiry,move,status,side", [
    (None, False, -0.5, "SKIPPED_NO_PREDICTION", None),
    ("PUT", False, -0.5, "SKIPPED_PREDICTION", None),
    ("NO_POSITION", True, -0.5, "SKIPPED_EXPIRY", None),
    ("NO_POSITION", False, 0.2, "SKIPPED_SMALL_MOVE", None),
    ("NO_POSITION", False, -0.25, "PLANNED", "PUT"),
    ("NO_POSITION", False, 0.3, "PLANNED", "CALL"),
])
def test_decide(prediction, expiry, move, status, side):
    assert mp.decide(prediction, expiry, move)[:2] == (status, side)


def test_morning_move_uses_the_previous_close_and_the_0940_close():
    r = mp.morning_read(candles(), 26100.0)
    assert r.move_pct == pytest.approx(100 * (25930 / 26100 - 1))
    assert r.range_pct == pytest.approx(100 * ((26000 + 15) - (25930 - 15)) / 26010)
    assert mp.morning_read(candles().iloc[:5], 26100.0) is None


def test_expiry_day_and_option_choice():
    insts = instruments(DAY) + instruments(date(2026, 12, 29))
    assert mp.is_expiry_day(insts, DAY)
    assert not mp.is_expiry_day(instruments(), DAY)
    o = mp.pick_option(insts, DAY, 25950.0, "PUT")
    assert o["expiry"] == date(2026, 12, 29) and o["instrument_type"] == "PE"
    assert mp.atm_strike(25930) == 25950.0 and mp.atm_strike(25920) == 25900.0


# --- steps ----------------------------------------------------------------------------------------

def test_full_day_plan_enter_exit(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING_CAPITAL", "1000000")
    monkeypatch.setenv("INTRADAY_CAPITAL_PCT", "0.5")
    store, market = FakeStore(), FakeMarket()
    r = mp.plan(store, market, DAY, at(9, 46))
    assert r["status"] == "PLANNED" and store.row["direction"] == "PUT"
    assert store.row["is_expiry_day"] is False and store.row["bigday_flagged"] is False

    r = mp.enter(store, market, DAY, at(14, 45, 5))
    assert r["status"] == "OPEN"
    assert store.row["option_symbol"] == "NIFTY26D2225950PE" and store.row["entry_price"] == 101.0
    assert store.row["quantity"] == 76 * 65  # half of 10 lakh at 101 x 65 a lot: 76 lots
    assert store.row["details"]["capital_budget"] == 500_000 and store.row["details"]["lots"] == 76

    Q = 76 * 65
    market.spot_price, market.bid, market.ask = 25900.0, 110.0, 111.0
    r = mp.exit_trade(store, market, DAY, at(15, 15, 2))
    assert r["status"] == "CLOSED" and store.row["exit_price"] == 110.0
    assert store.row["pnl"] == pytest.approx((110 - 101) * Q)
    assert store.row["spot_return_pct"] == pytest.approx(100 * -(25900 / 25930 - 1))

    # charges: a BUY at the entry and a SELL at the exit, priced as one MIS round trip
    (orders,) = market.charged
    assert [(o["transaction_type"], o["average_price"], o["quantity"], o["product"]) for o in orders] == \
        [("BUY", 101.0, Q, "MIS"), ("SELL", 110.0, Q, "MIS")]
    total = 21.0 + 20.0 + 110.0 * Q * 0.001
    assert store.row["charges_status"] == "CALCULATED"
    assert store.row["total_charges"] == pytest.approx(total)
    assert store.row["net_pnl"] == pytest.approx((110 - 101) * Q - total)
    assert store.row["net_return_pct"] == pytest.approx(100 * ((110 - 101) * Q - total) / (101 * Q))
    assert r["net_pnl"] == pytest.approx(store.row["net_pnl"])


def test_every_day_is_recorded_even_when_skipped():
    store = FakeStore(prediction="CALL")
    assert mp.plan(store, FakeMarket(), DAY, at(9, 46))["status"] == "SKIPPED_PREDICTION"
    assert store.row["morning_move_pct"] is not None and store.row["direction"] is None


def test_expiry_day_is_skipped():
    store = FakeStore(insts=instruments(DAY))
    assert mp.plan(store, FakeMarket(), DAY, at(9, 46))["status"] == "SKIPPED_EXPIRY"


def test_plan_waits_for_the_0940_candle_and_is_idempotent():
    store = FakeStore()
    assert mp.plan(store, FakeMarket(), DAY, at(9, 45, 10))["status"] == "WAIT" and store.row is None
    mp.plan(store, FakeMarket(), DAY, at(9, 46))
    assert mp.plan(store, FakeMarket(morning=candles([26200] * 6)), DAY, at(9, 50))["note"] == "already planned"
    assert store.row["direction"] == "PUT"


def test_entry_after_the_window_fails_and_exit_waits_for_1515():
    store = FakeStore(row=dict(status="PLANNED", direction="PUT"))
    assert mp.enter(store, FakeMarket(), DAY, at(14, 56))["status"] == "FAILED"
    store = FakeStore(row=dict(status="OPEN", direction="PUT", option_symbol="X", entry_price=100.0,
                               entry_spot=26000.0, quantity=65))
    market = FakeMarket()
    assert mp.exit_trade(store, market, DAY, at(15, 14))["status"] == "WAIT"
    assert market.quoted == [] and store.row["status"] == "OPEN"


def test_enter_does_nothing_unless_planned():
    store, market = FakeStore(row=dict(status="SKIPPED_SMALL_MOVE")), FakeMarket()
    assert mp.enter(store, market, DAY, at(14, 46))["note"] == "nothing to enter"
    assert market.quoted == []


CLOSED_ROW = dict(status="CLOSED", direction="PUT", option_symbol="NIFTY26D2225550PE", entry_price=65.75,
                  exit_price=66.2, entry_spot=25548.65, quantity=65, pnl=0.45 * 65, trade_date=DAY)


def test_a_failed_charge_calculation_keeps_the_trade_closed_and_can_be_retried():
    store = FakeStore(row=dict(CLOSED_ROW, status="OPEN"))
    market = FakeMarket(bid=66.2, ask=66.3)
    market.charges_error = "Kite down"
    r = mp.exit_trade(store, market, DAY, at(15, 15, 2))
    assert r["status"] == "CLOSED" and store.row["status"] == "CLOSED"
    assert store.row["charges_status"] == "FAILED" and "Kite down" in store.row["charges_error"]
    assert store.row.get("net_pnl") is None

    market.charges_error = None
    r = mp.charges(store, market, DAY, at(16, 0))
    assert r["charges_status"] == "CALCULATED" and store.row["charges_error"] is None
    assert store.row["net_pnl"] == pytest.approx(store.row["pnl"] - store.row["total_charges"])
    assert mp.charges(store, market, DAY, at(16, 1))["note"] == "charges already recorded"
    assert len(market.charged) == 1


def test_charges_step_backfills_a_closed_day_and_ignores_other_days():
    store, market = FakeStore(row=dict(CLOSED_ROW)), FakeMarket()
    assert mp.charges(store, market, DAY, at(10, 0))["charges_status"] == "CALCULATED"
    assert store.row["charges_detail"]["product"] == "MIS"
    assert store.row["charges_detail"]["entry"]["brokerage"] == 20.0

    store = FakeStore(row=dict(status="SKIPPED_PREDICTION"))
    assert mp.charges(store, market, DAY, at(10, 0))["note"] == "no closed trade"


def test_charge_fields_rejects_a_note_without_a_total():
    from intraday_analysis_service.live.charges import charge_fields
    with pytest.raises(ValueError):
        charge_fields(CLOSED_ROW, [{"charges": {"total": 1.0}}, {"charges": {}}])


# --- the morning move must still hold at 14:45 ------------------------------------------------------

@pytest.mark.parametrize("direction,day_open,spot,holds", [
    ("CALL", 25322.3, 25350.0, True),
    ("CALL", 25322.3, 25106.15, False),   # 2026-12-30: the morning's +0.99% was gone by 14:45
    ("CALL", 25322.3, 25322.3, False),    # at the open is not "still beyond" it
    ("PUT", 25730.15, 25548.65, True),    # 2026-12-21
    ("PUT", 25730.15, 25740.0, False),
    ("PUT", None, 25740.0, True),         # no day open recorded: not filtered
])
def test_still_holds(direction, day_open, spot, holds):
    assert mp.still_holds(direction, day_open, spot) is holds


def test_a_reversed_morning_move_is_skipped_at_entry():
    store = FakeStore(row=dict(status="PLANNED", direction="CALL", day_open=25322.3))
    market = FakeMarket(spot=25106.15)
    r = mp.enter(store, market, DAY, at(14, 45, 1))
    assert r["status"] == "SKIPPED_REVERSED" and store.row["status"] == "SKIPPED_REVERSED"
    assert store.row["entry_spot"] == 25106.15 and "25322.30" in store.row["reason"]
    assert market.quoted == []                       # no option quoted, nothing bought
    assert mp.enter(store, market, DAY, at(14, 46))["note"] == "nothing to enter"
    assert mp.exit_trade(store, market, DAY, at(15, 15, 2))["note"] == "nothing open"


def test_a_holding_morning_move_is_entered():
    store = FakeStore(row=dict(status="PLANNED", direction="CALL", day_open=25900.0))
    r = mp.enter(store, FakeMarket(spot=25930.0), DAY, at(14, 45, 1))
    assert r["status"] == "OPEN" and store.row["option_symbol"] == "NIFTY26D2225950CE"


# --- no intraday trade on a big-day straddle day ------------------------------------------------------

def test_decide_skips_a_straddle_day():
    assert mp.decide("NO_POSITION", False, 0.99, straddle_day=True)[:2] == ("SKIPPED_STRADDLE", None)
    assert mp.decide("CALL", False, 0.99, straddle_day=True)[0] == "SKIPPED_PREDICTION"


@pytest.mark.parametrize("flagged,status", [(True, "SKIPPED_STRADDLE"), (False, "PLANNED"), (None, "PLANNED")])
def test_plan_skips_only_a_scored_and_set_flag(flagged, status):
    store = FakeStore(flagged=flagged)   # None: no scored flag row, so no straddle is taken either
    assert mp.plan(store, FakeMarket(), DAY, at(9, 46))["status"] == status
    assert store.row["bigday_flagged"] is flagged


def test_size_is_the_lots_the_capital_share_buys(monkeypatch):
    assert mp.lots_for(500_000, 101.0, 65) == 76 and mp.lots_for(6_000, 101.0, 65) == 0
    monkeypatch.setenv("PAPER_TRADING_CAPITAL", "1000000")
    monkeypatch.setenv("INTRADAY_CAPITAL_PCT", "1")
    store, market = FakeStore(), FakeMarket()
    mp.plan(store, market, DAY, at(9, 46))
    mp.enter(store, market, DAY, at(14, 45, 5))
    assert store.row["quantity"] == 152 * 65  # all of it once the hit rate earns it


def test_entry_fails_when_the_capital_buys_no_lot(monkeypatch):
    monkeypatch.setenv("PAPER_TRADING_CAPITAL", "5000")
    monkeypatch.setenv("INTRADAY_CAPITAL_PCT", "0.5")
    store, market = FakeStore(), FakeMarket()
    mp.plan(store, market, DAY, at(9, 46))
    r = mp.enter(store, market, DAY, at(14, 45, 5))
    assert r["status"] == "FAILED" and "cannot buy one lot" in store.row["reason"]


@pytest.mark.parametrize("capital,pct,message", [
    (None, "0.5", "PAPER_TRADING_CAPITAL is not set"),
    ("1000000", None, "INTRADAY_CAPITAL_PCT is not set"),
    ("10,00,000", "0.5", "must be a plain number"),
    ("1000000", "50", "between 0 and 1"),
])
def test_entry_needs_the_capital_settings_and_touches_nothing_without_them(monkeypatch, capital, pct, message):
    for name, value in (("PAPER_TRADING_CAPITAL", capital), ("INTRADAY_CAPITAL_PCT", pct)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    store, market = FakeStore(), FakeMarket()
    mp.plan(store, market, DAY, at(9, 46))
    with pytest.raises(RuntimeError, match=message):
        mp.enter(store, market, DAY, at(14, 45, 5))
    assert store.row["status"] == "PLANNED"  # left for the scheduler's retry once the setting is fixed
