from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pandas as pd
import pytest

from technical_analysis_service.analysis.bigday.flag import build_inputs, score_inputs, wants_straddle
from technical_analysis_service.execution import straddle
from technical_analysis_service.execution.paper import LiveQuote, enter_due_paper_trades, monitor_open_paper_trades

IST = timezone(timedelta(hours=5, minutes=30))

# Inputs and scores from the research dataset (2024-2025 fit, scored out of sample).
DEC_02 = dict(gift_preopen_abs_pct=0.069524913094, first_candle_range_pct=0.489715395319,
              first_candle_abs_drift_pct=0.388749142465, vix_prev_close=15.77, atr_pct=1.389694378927,
              prev_range_pct=0.817425608700, avg_range_5d_pct=1.201559034879)
DEC_08 = dict(gift_preopen_abs_pct=0.032673457621, first_candle_range_pct=0.202625829868,
              first_candle_abs_drift_pct=0.100830012575, vix_prev_close=14.96, atr_pct=1.376832122016,
              prev_range_pct=0.949201030828, avg_range_5d_pct=1.100382615477)


def test_score_reproduces_the_research_scores():
    flagged = score_inputs(DEC_02)
    assert flagged.score == pytest.approx(0.796374244929, abs=1e-9)
    assert flagged.flagged and flagged.status == "SCORED"
    quiet = score_inputs(DEC_08)
    assert quiet.score == pytest.approx(0.522796409627, abs=1e-9)
    assert not quiet.flagged


def test_a_missing_input_is_never_flagged():
    result = score_inputs({**DEC_02, "gift_preopen_abs_pct": None})
    assert result.score is None and not result.flagged
    assert result.missing == ("gift_preopen_abs_pct",) and result.status == "MISSING_INPUTS"


def test_straddle_needs_no_position_and_a_scored_set_flag():
    flagged = {"status": "SCORED", "flagged": True}
    assert wants_straddle("NO_POSITION", flagged)
    assert not wants_straddle("CALL", flagged) and not wants_straddle("PUT", flagged)
    assert not wants_straddle("NO_POSITION", {"status": "SCORED", "flagged": False})
    assert not wants_straddle("NO_POSITION", {"status": "MISSING_INPUTS", "flagged": False})
    assert not wants_straddle("NO_POSITION", None)


def _signal_rows(signal_date: date, n: int = 5):
    return [dict(signal_date=signal_date - timedelta(days=i), open_915=100.0, high_day=101.0 + i * 0.1,
                 low_day=100.0, close_1515=100.5, atr14=1.0) for i in range(n)]


def test_build_inputs_matches_the_research_definitions():
    signal_date = date(2026, 12, 1)
    inputs = build_inputs(
        first_candle=dict(open=200.0, high=201.0, low=199.0, close=199.5),
        gift={"gift_0855": 100.0, "gift_0910": 99.0},
        vix_prev_close=15.0, signal_rows=_signal_rows(signal_date), signal_date=signal_date,
    )
    assert inputs["first_candle_range_pct"] == pytest.approx(1.0)
    assert inputs["first_candle_abs_drift_pct"] == pytest.approx(0.25)
    assert inputs["gift_preopen_abs_pct"] == pytest.approx(1.0)
    assert inputs["atr_pct"] == pytest.approx(1.0 / 100.5 * 100)
    assert inputs["prev_range_pct"] == pytest.approx(1.0)
    assert inputs["avg_range_5d_pct"] == pytest.approx(1.2)


def test_build_inputs_needs_the_signal_day_row_and_five_ranges():
    signal_date = date(2026, 12, 1)
    stale = build_inputs(None, None, None, _signal_rows(signal_date - timedelta(days=1)), signal_date)
    assert stale["atr_pct"] is None and stale["prev_range_pct"] is None and stale["avg_range_5d_pct"] is None
    short = build_inputs(None, None, None, _signal_rows(signal_date, n=4), signal_date)
    assert short["atr_pct"] is not None and short["avg_range_5d_pct"] is None


def _instrument(kind, expiry, strike=25800.0):
    return dict(instrument_token=1 if kind == "CE" else 2, tradingsymbol=f"NIFTY{expiry:%y%m%d}{int(strike)}{kind}",
                strike=strike, expiry=expiry, instrument_type=kind, lot_size=65)


def test_straddle_uses_the_nearest_expiry_after_the_trade_day():
    day = date(2026, 12, 15)
    rows = [_instrument("CE", day), _instrument("PE", day),                       # same-day expiry: skipped
            _instrument("CE", date(2026, 12, 22)),                               # no PE: skipped
            _instrument("CE", date(2026, 12, 29)), _instrument("PE", date(2026, 12, 29)),
            _instrument("CE", date(2026, 12, 29), strike=25850.0)]
    legs = straddle.pick_straddle_legs(rows, day, 25800.0)
    assert legs["CALL"]["expiry"] == legs["PUT"]["expiry"] == date(2026, 12, 29)
    assert legs["CALL"]["instrument_type"] == "CE" and legs["PUT"]["instrument_type"] == "PE"
    assert straddle.pick_straddle_legs(rows[:3], day, 25800.0) is None


def test_atm_strike_rounds_to_50():
    assert straddle.atm_strike(25812.4) == 25800.0
    assert straddle.atm_strike(25826.0) == 25850.0


def _quote(symbol, ask, when):
    return LiveQuote(symbol=symbol, last_price=ask, quote_time=when, best_bid_price=ask - 1,
                     best_bid_quantity=65, best_ask_price=ask, best_ask_quantity=65, raw={})


def _entry_setup(db):
    day = date(2026, 12, 2)
    legs = [_instrument("CE", date(2026, 12, 8)), _instrument("PE", date(2026, 12, 8))]
    db.insert_straddle_leg_signal.side_effect = [(11, "PLANNED"), (12, "PLANNED")]
    db.insert_paper_order.side_effect = [101, 102]
    prediction = {"signal_date": date(2026, 12, 1), "close_1515": 25989.7, "effective_prediction": "NO_POSITION"}
    return day, legs, prediction


@patch.object(straddle, "capture_paper_order_charges")
@patch.object(straddle, "_load_instruments")
@patch.object(straddle, "fetch_live_option_quote")
@patch.object(straddle, "_fetch_live_underlying_quote", return_value={"last_price": 25812.0})
def test_both_legs_open_together_with_the_same_size_and_no_target_or_stop(_spot, quote_mock, load_mock, _charges):
    db = Mock()
    day, legs, prediction = _entry_setup(db)
    load_mock.return_value = legs
    when = datetime(2026, 12, 2, 9, 28, tzinfo=IST)
    quote_mock.side_effect = [_quote("CE", 120.0, when), _quote("PE", 115.0, when)]
    with patch.dict("os.environ", {"PAPER_TRADING_CAPITAL": "100000", "PAPER_CAPITAL_PER_TRADE_PCT": "1"}):
        result = straddle.enter_straddle(db, None, day, prediction, "NIFTY", now=when, kite=Mock())

    assert result["status"] == "opened" and result["strike"] == 25800.0
    # 100000 / ((120 + 115) * 65) = 6.5 -> 6 lots on each leg
    assert result["lots"] == 6 and result["quantity"] == 390
    assert [c.args for c in db.set_paper_trade_quantity.call_args_list] == [(11, 390), (12, 390)]
    for call in db.open_paper_trade.call_args_list:
        assert call.kwargs["target_price"] is None and call.kwargs["stop_loss_price"] is None
    leg_rows = [c.args[0] for c in db.insert_straddle_leg_signal.call_args_list]
    assert {r["strategy_leg"] for r in leg_rows} == {"CALL", "PUT"}
    assert all(r["source_final_prediction"] == "NO_POSITION" and r["model_version"] == "cascade_v1"
               and r["prediction_strategy"] == "BigDayStraddle" for r in leg_rows)


@patch.object(straddle, "_load_instruments")
@patch.object(straddle, "fetch_live_option_quote")
@patch.object(straddle, "_fetch_live_underlying_quote", return_value={"last_price": 25812.0})
def test_no_leg_is_bought_when_either_quote_fails(_spot, quote_mock, load_mock):
    db = Mock()
    day, legs, prediction = _entry_setup(db)
    load_mock.return_value = legs
    when = datetime(2026, 12, 2, 9, 28, tzinfo=IST)
    quote_mock.side_effect = [_quote("CE", 120.0, when), RuntimeError("Stale quote for PE")]
    result = straddle.enter_straddle(db, None, day, prediction, "NIFTY", now=when, kite=Mock())

    assert result["status"] == "failed"
    db.insert_paper_order.assert_not_called()
    db.open_paper_trade.assert_not_called()
    assert sorted(c.args[:2] for c in db.set_paper_execution_signal_status.call_args_list) == [
        (11, "FAILED"), (12, "FAILED")]


def test_entry_is_refused_outside_the_morning_window():
    db = Mock()
    result = straddle.enter_straddle(db, None, date(2026, 12, 2), {"signal_date": date(2026, 12, 1)}, "NIFTY",
                                     now=datetime(2026, 12, 2, 11, 0, tzinfo=IST), kite=Mock())
    assert result["status"] == "skipped"
    db.insert_straddle_leg_signal.assert_not_called()


@pytest.mark.parametrize("prediction,flag,trades", [
    ("NO_POSITION", {"status": "SCORED", "flagged": True}, True),
    ("NO_POSITION", {"status": "SCORED", "flagged": False}, False),
    ("PUT", {"status": "SCORED", "flagged": True}, False),
    ("NO_POSITION", None, False),
])
@patch.object(straddle, "enter_straddle", return_value={"status": "opened"})
@patch.object(straddle, "get_database_client")
@patch.object(straddle, "get_settings")
def test_paper_entry_reads_both_the_prediction_and_the_flag(_settings, db_factory, enter_mock, prediction, flag, trades):
    db = Mock()
    db_factory.return_value = db
    db.get_daily_prediction_for_trade_date.return_value = {"signal_date": date(2026, 12, 1),
                                                           "effective_prediction": prediction}
    db.get_bigday_flag.return_value = flag
    result = straddle.enter_flagged_straddle(date(2026, 12, 2))
    assert (result["status"] == "opened") is trades
    assert enter_mock.called is trades
    db.get_bigday_flag.assert_called_once_with(date(2026, 12, 2), "bigday_flag_v1", "NIFTY")


@patch("technical_analysis_service.execution.paper.fetch_live_option_quote")
@patch("technical_analysis_service.execution.paper.KiteClient")
@patch("technical_analysis_service.execution.paper.get_database_client")
@patch("technical_analysis_service.execution.paper.get_settings")
def test_single_option_entry_never_touches_straddle_legs(_settings, db_factory, _kite, quote_mock):
    db = Mock()
    db_factory.return_value = db
    db.list_paper_execution_signals.return_value = [{"id": 11, "strategy_leg": "CALL"}, {"id": 12, "strategy_leg": "PUT"}]
    result = enter_due_paper_trades(date(2026, 12, 2))
    assert result == {"planned": 2, "opened": 0, "failed": 0, "skipped": 2}
    quote_mock.assert_not_called()
    db.set_paper_execution_signal_status.assert_not_called()


@pytest.mark.parametrize("minute,closed", [(5, 0), (10, 1)])
@patch("technical_analysis_service.execution.paper.capture_paper_order_charges")
@patch("technical_analysis_service.execution.paper.fetch_live_option_quote")
@patch("technical_analysis_service.execution.paper.KiteClient")
@patch("technical_analysis_service.execution.paper.get_database_client")
@patch("technical_analysis_service.execution.paper.get_settings")
def test_monitor_closes_straddle_legs_at_1510_even_without_eod_exit(
        _settings, db_factory, _kite, quote_mock, _charges, minute, closed):
    db = Mock()
    db_factory.return_value = db
    db.list_open_paper_trades.return_value = [{
        "id": 11, "paper_trade_date": "2026-12-02", "option_symbol": "NIFTY26D0825800CE",
        "prediction_strategy": "BigDayStraddle", "entry_price": 120.0, "lot_size": 65, "quantity": 390,
        "target_1_price": None, "stop_loss_price": None,
    }]
    quote_mock.return_value = _quote("CE", 90.0, datetime(2026, 12, 2, 15, minute, tzinfo=IST))
    result = monitor_open_paper_trades(force_eod_exit=False)

    assert result["closed"] == closed
    db.trigger_paper_oco_target.assert_not_called()
    db.ratchet_paper_trade_targets.assert_not_called()
    if closed:
        assert db.close_paper_trade.call_args.kwargs["exit_reason"] == "EOD_FORCE_EXIT"


def test_prediction_job_records_the_flag_for_the_latest_trade_day():
    from technical_analysis_service.scripts.daily_NIFTY import daily_nifty_prediction as job
    latest = pd.Series({"signal_date": "2026-12-01", "next_trade_date": "2026-12-02", "vix_close": 15.77})
    row = {"trade_date": date(2026, 12, 2), "status": "SCORED", "flagged": True, "score": 0.79,
           "threshold": 0.6156, "missing_inputs": None}
    with patch("technical_analysis_service.analysis.bigday.flag.record_bigday_flag", return_value=row) as rec:
        assert job._record_bigday_flag(Mock(), latest, "nifty")["flagged"] is True
    rec.assert_called_once_with(rec.call_args.args[0], date(2026, 12, 2), date(2026, 12, 1), 15.77, "NIFTY")


def test_a_flag_failure_never_fails_the_prediction_job():
    from technical_analysis_service.scripts.daily_NIFTY import daily_nifty_prediction as job
    latest = pd.Series({"signal_date": "2026-12-01", "next_trade_date": "2026-12-02", "vix_close": None})
    db = Mock()
    with patch("technical_analysis_service.analysis.bigday.flag.record_bigday_flag", side_effect=RuntimeError("db down")):
        assert job._record_bigday_flag(db, latest, "NIFTY") is None
    db.conn.rollback.assert_called_once()


def test_pre_open_saves_the_0850_candle_as_gift_0855():
    from technical_analysis_service.scripts.daily_NIFTY import daily_NIFTYGift_snapshot as gift
    day = date(2026, 12, 2)
    candles = [{"date": datetime(2026, 12, 2, 8, 45), "close": 25880.0},
               {"date": datetime(2026, 12, 2, 8, 50), "close": 25890.0}]
    db = Mock()
    with patch.object(gift, "_fetch_candles", return_value=candles):
        assert gift.save_gift_0855(db, Mock(), day) == 25890.0
    db.upsert_gift_nifty_0855.assert_called_once_with([(day, 25890.0)])
    with patch.object(gift, "_fetch_candles", side_effect=RuntimeError("Kite down")):
        assert gift.save_gift_0855(Mock(), Mock(), day) is None
