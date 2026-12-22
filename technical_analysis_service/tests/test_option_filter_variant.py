"""The option-filter variant: selection rule, email line, comparison report."""
from datetime import date

from technical_analysis_service.analysis.optionselection import pipeline
from technical_analysis_service.analysis.optionselection.variants import MIN_PREV_SESSION_VOLUME, variant_model_version
from technical_analysis_service.scripts.daily_NIFTY import daily_morning_email as morning
from technical_analysis_service.scripts.daily_NIFTY.option_filter_variant_report import build_report
from technical_analysis_service.tests.test_optionselection_liquidity import DATA, _prev_stats, _tight_quotes


def _select(monkeypatch, min_volume, session=DATA["prev_session"]):
    from technical_analysis_service.analysis.optionselection import option_selector
    from technical_analysis_service.analysis.optionselection.schema import OptionContract

    monkeypatch.setattr(option_selector, "load_option_chain_with_calcs",
                        lambda *a, **k: [OptionContract(**c) for c in DATA["contracts"]])
    monkeypatch.setattr(option_selector, "load_prev_session_liquidity",
                        lambda *a, **k: (session, _prev_stats() if session else {}))
    view = pipeline.prediction_to_underlying_view(DATA["prediction"], "NIFTY")
    return option_selector.select_option_strategy(
        object(), view, DATA["spot"], "2026-12-22 09:20:00", DATA["iv_history"] or None,
        fetch_live_quotes=_tight_quotes, min_prev_session_volume=min_volume,
    )


def _pick(result):
    return result.selected_strategy.legs[0].contract if result.selected_strategy and result.selected_strategy.legs else None


def test_variant_name():
    assert variant_model_version("cascade_v1") == "cascade_v1_vol50k"


def test_variant_only_picks_contracts_that_traded_enough_the_day_before(monkeypatch):
    production = _pick(_select(monkeypatch, None))
    variant = _pick(_select(monkeypatch, MIN_PREV_SESSION_VOLUME))
    assert production is not None and variant is not None
    assert variant.volume >= MIN_PREV_SESSION_VOLUME
    if production.volume >= MIN_PREV_SESSION_VOLUME:
        assert variant.tradingsymbol == production.tradingsymbol


def test_variant_falls_back_to_production_when_no_session_is_stored(monkeypatch):
    production = _pick(_select(monkeypatch, None, session=None))
    variant = _pick(_select(monkeypatch, MIN_PREV_SESSION_VOLUME, session=None))
    assert production.tradingsymbol == variant.tradingsymbol


def test_memoised_fetcher_calls_kite_once():
    calls = []
    fetch = pipeline._memoised(lambda keys: calls.append(keys) or {"k": 1})
    assert fetch(["a"]) == fetch(["a"]) == {"k": 1} and len(calls) == 1
    assert pipeline._memoised(None) is None


SUMMARY = {"direction": "CALL", "option_instrument": "NIFTY2711225450CE"}


def test_email_variant_line():
    assert "not run" in morning.variant_lines(SUMMARY, None)[1]
    same = {"selection": {"primary_buy_symbol": "NIFTY2711225450CE"}}
    assert "same contract as above" in morning.variant_lines(SUMMARY, same)[1]
    none = {"selection": {"primary_buy_symbol": None, "no_trade_reason": "No candidates passed base filters"}}
    assert "no trade (No candidates passed base filters)" in morning.variant_lines(SUMMARY, none)[1]
    diff = {"selection": {"primary_buy_symbol": "NIFTY2710525500CE"},
            "trades": [{"trade_status": "OPEN", "entry_price": 512.5}]}
    assert "picked NIFTY2710525500CE [OPEN] entry 512.50" in morning.variant_lines(SUMMARY, diff)[1]
    _, text, _ = morning.build_message(date(2026, 12, 23), "NIFTY", {**SUMMARY, "signal_date": "2026-12-22"}, [], "", None, diff)
    assert "Option filter test" in text


def test_report_counts_a_shared_trade_for_both():
    rows = [
        (date(2026, 12, 23), "A", "CLOSED", 0.10, "A", None, True, None, None),
        (date(2026, 12, 24), "B", "CLOSED", -0.05, "C", None, False, "CLOSED", 0.02),
        (date(2026, 12, 28), "D", "CLOSED", 0.04, None, "No candidates passed base filters", False, None, None),
    ]
    text = "\n".join(build_report(rows))
    assert "picks differ: 2" in text
    assert "base     closed trades 3" in text and "total return +9.00%" in text
    assert "variant  closed trades 2" in text and "total return +12.00%" in text
