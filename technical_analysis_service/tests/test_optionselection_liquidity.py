"""Option selection judges volume on the previous session and the spread on a live quote.

Replays 2026-12-22: a CALL signal whose 09:15:12 option snapshot had zero same-day
volume everywhere and wide opening spreads, so every call was rejected.
"""
import json
from datetime import date
from pathlib import Path

import pytest

from technical_analysis_service.analysis.optionselection import option_selector, pipeline
from technical_analysis_service.analysis.optionselection.live_quotes import refresh_contract_quotes
from technical_analysis_service.analysis.optionselection.option_features import compute_option_features_for_chain
from technical_analysis_service.analysis.optionselection.repository import apply_prev_session_liquidity
from technical_analysis_service.analysis.optionselection.schema import OptionContract
from technical_analysis_service.scripts.daily_NIFTY import daily_morning_email as morning

DATA = json.loads((Path(__file__).parent / "data" / "optionselection_2026_12_22.json").read_text())
SPOT = DATA["spot"]
TRADE_DATE = "2026-12-22"


def _contracts() -> list[OptionContract]:
    return [OptionContract(**c) for c in DATA["contracts"]]


def _prev_stats() -> dict[int, tuple]:
    return {int(k): tuple(v) for k, v in DATA["prev_stats"].items()}


def _by_symbol(contracts):
    return {c.tradingsymbol: c for c in contracts}


def _tight_quotes(keys):
    """A live book at 09:24 with a 1% spread around the stored last price."""
    stored = _by_symbol(_contracts())
    out = {}
    for key in keys:
        c = stored[key.split(":", 1)[1]]
        out[key] = {
            "last_price": c.last_price,
            "depth": {"buy": [{"price": round(c.last_price * 0.995, 2)}], "sell": [{"price": round(c.last_price * 1.005, 2)}]},
            "timestamp": "2026-12-22 09:24:01",
        }
    return out


def _select(monkeypatch, prev=(DATA["prev_session"], None), fetch=None):
    session, stats = prev
    monkeypatch.setattr(option_selector, "load_option_chain_with_calcs", lambda *a, **k: _contracts())
    monkeypatch.setattr(
        option_selector, "load_prev_session_liquidity",
        lambda *a, **k: (session, _prev_stats() if stats is None else stats),
    )
    view = pipeline.prediction_to_underlying_view(DATA["prediction"], "NIFTY")
    diag: dict = {}
    result = option_selector.select_option_strategy(
        object(), view, SPOT, f"{TRADE_DATE} 09:20:00", DATA["iv_history"] or None,
        fetch_live_quotes=fetch, diagnostics=diag,
    )
    return result, diag


def test_old_basis_reproduces_the_miss():
    feats = compute_option_features_for_chain(_contracts(), SPOT, TRADE_DATE, DATA["iv_history"])
    f = feats["NIFTY2710525400CE"]
    assert "volume missing or zero" in f.rejection_reasons and f.liquidity_score == 50


def test_previous_session_volume_replaces_opening_volume():
    contracts = apply_prev_session_liquidity(_contracts(), DATA["prev_session"], _prev_stats())
    c = _by_symbol(contracts)["NIFTY2710525400CE"]
    assert c.liquidity_basis == "prev_session" and c.volume == 80470
    feats = compute_option_features_for_chain(contracts, SPOT, TRADE_DATE, DATA["iv_history"])
    assert "volume missing or zero" not in feats["NIFTY2710525400CE"].rejection_reasons
    # A contract that barely traded the day before is still marked down.
    assert "volume missing or zero" in feats["NIFTY2711925450CE"].rejection_reasons


def test_on_the_opening_snapshot_only_the_7_day_expiry_has_a_tight_spread(monkeypatch):
    # Without a live quote, the 2-week expiries still have wide opening spreads; only the
    # most traded contract, the 29 Dec expiry 7 days out, is tight enough at 09:15.
    result, diag = _select(monkeypatch)
    assert diag["liquidity_session"] == "2026-12-21"
    leg = result.selected_strategy.legs[0]
    assert leg.contract.expiry == "2026-12-29" and leg.features.days_to_expiry == 7
    assert leg.features.spread_pct <= 0.05


def test_previous_session_volume_plus_live_spread_selects_a_call(monkeypatch):
    result, diag = _select(monkeypatch, fetch=_tight_quotes)
    assert diag["live_quotes_refreshed"] > 0
    assert result.no_trade_reason is None
    leg = result.selected_strategy.legs[0]
    assert leg.contract.option_type == "CE"
    # Jan 19 contracts barely traded the previous session, so they stay out.
    assert leg.contract.expiry in {"2027-01-05", "2027-01-12"}
    assert leg.contract.liquidity_basis == "prev_session"


def test_live_quote_failure_falls_back_to_the_snapshot(monkeypatch):
    def boom(keys):
        raise RuntimeError("kite down")

    result, diag = _select(monkeypatch, fetch=boom)
    assert diag["live_quotes_refreshed"] == 0
    # Falls back to the stored snapshot, so it picks what the snapshot alone allows.
    assert result.selected_strategy.legs[0].contract.expiry == "2026-12-29"


def test_live_quotes_pick_the_farthest_expiry_within_two_weeks(monkeypatch):
    result, _ = _select(monkeypatch, fetch=_tight_quotes)
    leg = result.selected_strategy.legs[0]
    assert 7 <= leg.features.days_to_expiry <= 15
    assert leg.contract.expiry == "2027-01-05"  # 14 days out; 12 Jan (21 days) is too far


def test_untraded_contract_is_never_tradeable():
    # 2026-12-28 picked NIFTY2711925150CE, which had no volume and no open interest the
    # session before: the -20/-20 penalties left it exactly on the pass mark.
    base = _contracts()[0]
    from dataclasses import replace
    dead = replace(base, volume=0, open_interest=0, liquidity_basis="prev_session")
    f = compute_option_features_for_chain([dead], SPOT, TRADE_DATE, DATA["iv_history"])[dead.tradingsymbol]
    assert not f.is_tradeable
    assert "no volume in the previous session" in f.rejection_reasons
    assert "no open interest" in f.rejection_reasons
    no_oi = replace(base, volume=1000, open_interest=0, liquidity_basis="prev_session")
    assert not compute_option_features_for_chain([no_oi], SPOT, TRADE_DATE, DATA["iv_history"])[no_oi.tradingsymbol].is_tradeable


def test_no_stored_session_does_not_judge_volume():
    contracts = apply_prev_session_liquidity(_contracts(), None, {})
    assert {c.liquidity_basis for c in contracts} == {"unavailable"}
    feats = compute_option_features_for_chain(contracts, SPOT, TRADE_DATE, DATA["iv_history"])
    assert all("volume missing or zero" not in f.rejection_reasons for f in feats.values())


def test_empty_or_crossed_live_book_keeps_the_stored_quote():
    contracts = _contracts()
    target = next(i for i, c in enumerate(contracts) if c.tradingsymbol == "NIFTY2710525400CE")
    key = "NFO:NIFTY2710525400CE"
    quotes = {key: {"last_price": 1.0, "depth": {"buy": [{"price": 500}], "sell": [{"price": 400}]}}}
    out, n = refresh_contract_quotes(contracts, lambda keys: quotes, SPOT, TRADE_DATE)
    assert n == 0 and out[target] == contracts[target]


def test_live_quotes_never_used_for_a_past_date():
    assert pipeline._live_quote_fetcher("2020-01-01") is None


def test_email_states_why_selection_found_no_trade():
    summary = {"signal_date": "2026-12-21", "direction": "CALL", "selected_strategy": "UptrendSelloffCall",
               "option_instrument": None, "no_trade_reason": "No candidates passed base filters", "news_score": -0.12}
    _, text, _ = morning.build_message(date(2026, 12, 22), "NIFTY", summary, [], "")
    assert "Option selection found no trade: No candidates passed base filters" in text
