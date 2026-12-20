from __future__ import annotations

from datetime import date, time

import pandas as pd
import pytest

from intraday_analysis_service.backtest.dataset import Day
from intraday_analysis_service.backtest.engine import simulate
from intraday_analysis_service.backtest.scalp import Setting, scalp_day, summarise
from intraday_analysis_service.config import BacktestConfig
from intraday_analysis_service.signals.opening import read_opening
from intraday_analysis_service.tests.test_intraday import flat_session, frame


def test_hold_limit_exits_at_the_last_allowed_candle():
    s = frame([(100, 100.05, 99.95, 100.02), (100.02, 100.06, 99.97, 100.04), (100.04, 100.08, 100, 100.07),
               (100.07, 100.5, 100, 100.4)])
    t = simulate(s, 0, "CALL", 0.002, 0.002, max_hold=3)
    assert t.exit_reason == "HOLD" and t.exit_idx == 2 and t.exit_price == pytest.approx(100.07)


def test_both_hit_is_flagged_and_counted_as_a_stop():
    t = simulate(frame([(100, 100.2, 99.8, 100)]), 0, "CALL", 0.001, 0.001)
    assert t.exit_reason == "STOP" and t.both_hit


def _engulf(s, i):
    s.loc[i - 1, ["open", "high", "low", "close"]] = [26003.5, 26005, 25996, 26002.5]
    s.loc[i, ["open", "high", "low", "close"]] = [25996, 26020, 25995, 26018]


def test_several_trades_a_day_without_overlap():
    s = flat_session()
    for i in (9, 11, 21):     # 11 falls inside the first trade's 30-minute hold, so it is skipped
        _engulf(s, i)
    day = Day(date(2026, 12, 2), s, "NO_POSITION", read_opening(s, None, 3, 0.002))
    rows = [r for r in scalp_day(day, BacktestConfig(), [Setting(0.002, 0.002, 6)])
            if r["pattern"] == "engulfing" and r["filter"] == "any"]
    assert [r["signal_time"] for r in rows] == [time(10, 0), time(11, 0)]
    assert all(r["side"] == "CALL" for r in rows)
    assert "opposite_return_pct" in rows[0]


def test_edge_is_pattern_side_minus_opposite_side():
    trades = pd.DataFrame(dict(
        trade_date=[date(2025, 1, 2)] * 3, setting="x", pattern="p", filter="any", exit_reason="TARGET",
        both_hit=[False, True, False], return_pct=[0.2, -0.1, 0.2], best_case_pct=[0.2, 0.1, 0.2],
        opposite_return_pct=[-0.2, -0.1, 0.0]))
    row = summarise(trades, {"train": 2, "test": 1}, date(2025, 12, 31), 0.0002).iloc[0]
    assert row["edge"] == pytest.approx(0.2) and row["per_day"] == 1.5
    assert row["avg_net"] == pytest.approx(0.1 - 0.02) and row["both_hit_pct"] == pytest.approx(33.3)
