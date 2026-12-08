from datetime import date, datetime
from types import SimpleNamespace

from technical_analysis_service.scripts.backfill_NIFTY import (
    backfill_india_vix, backfill_nifty_oi_regime, backfill_nifty_option_pcr, backfill_nifty_volume, backfill_underlying,
)
from technical_analysis_service.scripts.Common import calculate_underlying_features
from technical_analysis_service.scripts.daily_NIFTY import daily_market_refresh as refresh

D = date(2026, 12, 8)
TOKENS = {"NIFTY": 256265, "BANKNIFTY": 260105}


def _candle(hh, mm):
    return {"date": datetime(2026, 12, 8, hh, mm), "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 0}


class FakeKite:
    def __init__(self):
        self.calls = []

    def historical_data(self, token, start, end, interval, continuous, oi):
        self.calls.append((token, interval))
        if interval == "day":
            return [{"date": datetime(2026, 12, 8), "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 0}]
        return [_candle(9, 10), _candle(9, 15), _candle(15, 15), _candle(15, 20), _candle(15, 25), _candle(15, 30)]


class FakeDb:
    def __init__(self):
        self.candles = []

    def connect(self): pass
    def close(self): pass
    def get_watched_instruments(self, instrument_type):
        return [SimpleNamespace(tradingsymbol=s, instrument_token=t) for s, t in TOKENS.items()]
    def upsert_underlying_snapshots(self, rows): return {"inserted": len(rows)}
    def upsert_underlying_candles_5m(self, rows):
        self.candles.extend(rows)
        return {"inserted": len(rows)}


def _run(monkeypatch, underlyings):
    kite, db, feature_calls = FakeKite(), FakeDb(), []
    monkeypatch.setattr(refresh, "get_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(refresh, "KiteClient", lambda s: SimpleNamespace(kite=kite, authenticate=lambda: None))
    monkeypatch.setattr(refresh, "get_database_client", lambda s: db)
    monkeypatch.setattr(backfill_underlying, "run_backfill_underlying_data", lambda **kw: {})
    monkeypatch.setattr(calculate_underlying_features, "run_calculate_underlying_features",
                        lambda **kw: feature_calls.append(kw["underlyings"]) or {})
    monkeypatch.setattr(backfill_nifty_volume, "run_volume_backfill", lambda a, b: {})
    monkeypatch.setattr(backfill_nifty_option_pcr, "run_backfill_nifty_option_pcr", lambda a, b: {})
    monkeypatch.setattr(backfill_nifty_oi_regime, "run_backfill_nifty_oi_regime", lambda a, b: {})
    monkeypatch.setattr(backfill_india_vix, "run_backfill_india_vix", lambda a, b: {})
    refresh.run_supabase_daily_market_refresh(D, D, underlyings)
    return kite, db, feature_calls


def test_candles_keep_the_closing_bars_through_1525(monkeypatch):
    _, db, _ = _run(monkeypatch, ["NIFTY"])
    nifty_times = sorted(r[2].strftime("%H:%M") for r in db.candles if r[0] == "NIFTY")
    assert nifty_times == ["09:15", "15:15", "15:20", "15:25"]


def test_nifty_refresh_also_stores_banknifty_candles_but_not_its_features(monkeypatch):
    kite, db, feature_calls = _run(monkeypatch, None)  # scheduled default = NIFTY
    assert {r[0] for r in db.candles} == {"NIFTY", "BANKNIFTY"}
    assert (TOKENS["BANKNIFTY"], "5minute") in kite.calls
    assert (TOKENS["BANKNIFTY"], "day") not in kite.calls
    assert feature_calls == [["NIFTY"]]


def test_banknifty_candles_are_not_fetched_twice_when_requested_explicitly(monkeypatch):
    kite, _, _ = _run(monkeypatch, ["NIFTY", "BANKNIFTY"])
    assert kite.calls.count((TOKENS["BANKNIFTY"], "5minute")) == 1
