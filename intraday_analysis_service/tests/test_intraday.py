from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pandas as pd
import pytest

from intraday_analysis_service.backtest.engine import simulate
from intraday_analysis_service.backtest.report import summary_table
from intraday_analysis_service.backtest.rules import allowed, day_trades
from intraday_analysis_service.config import BacktestConfig
from intraday_analysis_service.data import build_sessions
from intraday_analysis_service.signals.opening import OpeningRead, read_opening
from intraday_analysis_service.signals.patterns import (PATTERNS, engulfing, inside_bar_breakout, pin_bar,
                                                        star, strong_candle, three_in_a_row)


def frame(ohlc: list[tuple[float, float, float, float]], start: time = time(9, 15)) -> pd.DataFrame:
    t0 = datetime.combine(date(2026, 12, 2), start)
    return pd.DataFrame([dict(time=(t0 + timedelta(minutes=5 * i)).time(), open=o, high=h, low=l, close=c)
                         for i, (o, h, l, c) in enumerate(ohlc)])


def flat_session(n: int = 72, price: float = 26000.0) -> pd.DataFrame:
    """A quiet session: small alternating candles that match no pattern."""
    rows = []
    for i in range(n):
        o = price + (2 if i % 2 else -2)
        rows.append((o, o + 3, o - 3, o + (1 if i % 2 else -1)))
    return frame(rows)


# --- patterns --------------------------------------------------------------------------------------

def test_engulfing_bull_and_bear():
    s = frame([(100, 101, 98, 99), (98.8, 101.5, 98.5, 101.2)])
    assert engulfing(s).tolist() == [0, 1]
    s = frame([(100, 102, 99.5, 101), (101.2, 101.5, 98.5, 99.5)])
    assert engulfing(s).tolist() == [0, -1]


def test_pin_bar_needs_the_prior_move():
    falling = [(110 - i, 110.5 - i, 109 - i, 109.2 - i) for i in range(4)]
    hammer = (106.0, 106.2, 104.0, 106.1)
    assert pin_bar(frame(falling + [hammer])).iloc[-1] == 1
    rising = [(100 + i, 101.2 + i, 99.8 + i, 101 + i) for i in range(4)]
    assert pin_bar(frame(rising + [hammer])).iloc[-1] == 0


def test_three_in_a_row():
    up = frame([(100, 101.1, 99.9, 101), (101, 102.1, 100.9, 102), (102, 103.1, 101.9, 103)])
    assert three_in_a_row(up).tolist() == [0, 0, 1]
    down = frame([(103, 103.1, 101.9, 102), (102, 102.1, 100.9, 101), (101, 101.1, 99.9, 100)])
    assert three_in_a_row(down).tolist() == [0, 0, -1]


def test_inside_bar_breakout():
    s = frame([(100, 104, 96, 101), (101, 102, 99, 100), (100, 105, 99.5, 104.5)])
    assert inside_bar_breakout(s).tolist() == [0, 0, 1]
    s = frame([(100, 104, 96, 101), (101, 102, 99, 100), (100, 100.5, 95, 95.5)])
    assert inside_bar_breakout(s).tolist() == [0, 0, -1]


def test_star():
    s = frame([(105, 105.2, 99.8, 100), (100, 100.6, 99.4, 100.3), (100.4, 104.2, 100.2, 104)])
    assert star(s).tolist() == [0, 0, 1]


def test_strong_candle_must_beat_the_last_hour():
    quiet = [(100 + (i % 2), 101.2 + (i % 2), 99.8 + (i % 2), 100.5 + (i % 2)) for i in range(12)]
    spike = (101, 104.1, 100.9, 104)
    assert strong_candle(frame(quiet + [spike])).iloc[-1] == 1
    small = (101, 101.8, 100.9, 101.7)
    assert strong_candle(frame(quiet + [small])).iloc[-1] == 0


@pytest.mark.parametrize("name", sorted(PATTERNS))
def test_patterns_never_look_ahead(name):
    """A pattern's value at candle i must not change when later candles change."""
    base = flat_session(30)
    base.loc[10:14, ["open", "high", "low", "close"]] = [[26000, 26030, 25990, 26025], [26025, 26060, 26020, 26055],
                                                         [26055, 26090, 26050, 26085], [26090, 26092, 26020, 26030],
                                                         [26020, 26100, 26010, 26095]]
    before = PATTERNS[name](base).iloc[:15].tolist()
    changed = base.copy()
    changed.loc[15:, ["open", "high", "low", "close"]] = changed.loc[15:, ["open", "high", "low", "close"]] * 1.01
    assert PATTERNS[name](changed).iloc[:15].tolist() == before


# --- opening read and data -------------------------------------------------------------------------

def test_opening_read_over_three_candles():
    s = frame([(100, 100.2, 99.5, 99.7), (99.7, 99.9, 99.6, 99.8), (99.8, 99.85, 99.6, 99.7), (99.7, 100, 99, 99.5)])
    r = read_opening(s, prev_close=100.5, candles=3, threshold=0.002)
    assert r.drift_pct == pytest.approx(-0.003)
    assert r.gap_pct == pytest.approx(100 / 100.5 - 1)
    assert r.bias == "PUT" and r.range_high == 100.2 and r.range_low == 99.5
    assert read_opening(s, None, 3, 0.004).bias is None


def test_sessions_skip_short_and_filled_in_days():
    good = flat_session().assign(trade_date=date(2026, 12, 2))
    short = flat_session(60).assign(trade_date=date(2026, 12, 3))
    filled = flat_session().assign(trade_date=date(2026, 12, 4))
    filled.loc[70, ["open", "high", "low", "close"]] = 26000.0
    s = build_sessions(pd.concat([good, short, filled]), time(15, 10))
    assert list(s.days) == [date(2026, 12, 2)]
    assert set(s.skipped) == {date(2026, 12, 3), date(2026, 12, 4)}


# --- engine ---------------------------------------------------------------------------------------

def test_target_and_stop_and_time_exit():
    s = frame([(100, 100, 100, 100), (100, 100.7, 99.9, 100.5), (100.5, 100.6, 99, 99.2)])
    t = simulate(s, 1, "CALL", 0.006, 0.006)
    assert t.exit_reason == "TARGET" and t.return_pct == pytest.approx(0.6)
    t = simulate(s, 2, "PUT", 0.006, 0.006)
    assert t.exit_reason == "TARGET" and t.exit_price == pytest.approx(100.5 * 0.994)
    t = simulate(frame([(100, 100.2, 99.9, 100.1), (100.1, 100.3, 100, 100.2)]), 0, "CALL", 0.006, 0.006)
    assert t.exit_reason == "TIME" and t.return_pct == pytest.approx(0.2)


def test_a_candle_reaching_both_counts_as_a_stop():
    s = frame([(100, 100.7, 99.3, 100)])
    assert simulate(s, 0, "CALL", 0.006, 0.006).exit_reason == "STOP"


# --- rules ----------------------------------------------------------------------------------------

def _opening(bias):
    return OpeningRead(100.0, -0.003 if bias == "PUT" else 0.003 if bias == "CALL" else 0.0, None, 101, 99, bias)


def test_filters():
    put = _opening("PUT")
    assert allowed("any", "CALL", put, "NO_POSITION")
    assert allowed("with_drift", "PUT", put, "CALL") and not allowed("with_drift", "CALL", put, "CALL")
    assert allowed("with_prediction", "CALL", put, "CALL") and not allowed("with_prediction", "PUT", put, "NO_POSITION")
    assert allowed("with_drift_and_prediction", "PUT", put, "PUT")
    assert not allowed("with_drift_and_prediction", "PUT", put, "CALL")
    assert allowed("no_position_with_drift", "PUT", put, "NO_POSITION")
    assert not allowed("no_position_with_drift", "PUT", put, "PUT")


def test_a_pattern_trades_at_the_next_candle_open_once_a_day():
    s = flat_session()
    # bullish engulfing completed on the 10:00 candle (index 9) and again at 11:00 (index 21)
    for i in (9, 21):
        s.loc[i - 1, ["open", "high", "low", "close"]] = [26003.5, 26005, 25996, 26002.5]
        s.loc[i, ["open", "high", "low", "close"]] = [25996, 26020, 25995, 26018]
    cfg = BacktestConfig()
    rows = day_trades(date(2026, 12, 2), s, read_opening(s, None, 3, 0.002), "NO_POSITION", cfg)
    eng = [r for r in rows if r["rule"] == "engulfing:any"]
    assert len(eng) == 1
    assert eng[0]["signal_time"] == time(10, 0) and eng[0]["entry_time"] == time(10, 5)
    assert eng[0]["entry_price"] == s.loc[10, "open"] and eng[0]["side"] == "CALL"
    assert not [r for r in rows if r["rule"] == "baseline:prediction"]


def test_no_entry_after_the_last_entry_time():
    s = flat_session()
    i = 66   # 14:45 candle -> entry 14:50, after 14:30
    s.loc[i - 1, ["open", "high", "low", "close"]] = [26003.5, 26005, 25996, 26002.5]
    s.loc[i, ["open", "high", "low", "close"]] = [25996, 26020, 25995, 26018]
    rows = day_trades(date(2026, 12, 2), s, read_opening(s, None, 3, 0.002), "CALL", BacktestConfig())
    assert not [r for r in rows if r["pattern"] == "engulfing"]


def test_summary_splits_train_and_test():
    trades = pd.DataFrame([
        dict(trade_date=date(2025, 3, 3), rule="r", exit_reason="TARGET", return_pct=0.6, best_pct=0.6),
        dict(trade_date=date(2026, 3, 3), rule="r", exit_reason="STOP", return_pct=-0.6, best_pct=0.1),
    ])
    days = pd.DataFrame(dict(trade_date=[date(2025, 3, 3), date(2025, 3, 4), date(2026, 3, 3)]))
    t = summary_table(trades, days, date(2025, 12, 31)).set_index("sample")
    assert t.loc["train", "trades"] == 1 and t.loc["train", "fire_rate_pct"] == 50.0
    assert t.loc["test", "stop_pct"] == 100.0 and t.loc["2026", "avg_return_pct"] == -0.6
