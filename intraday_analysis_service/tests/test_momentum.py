from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from intraday_analysis_service.backtest.dataset import Day
from intraday_analysis_service.backtest.momentum import analyse, day_returns
from intraday_analysis_service.signals.opening import read_opening
from intraday_analysis_service.tests.test_intraday import flat_session


def test_day_returns_use_the_right_candles():
    s = flat_session()
    s.loc[5, "close"] = 26100.0            # 09:40 candle closes at 09:45
    s.loc[59, "close"] = 26000.0           # 14:10 candle closes at 14:15
    s.loc[66, "open"] = 26050.0            # 14:45 candle opens
    s.loc[71, "close"] = 26076.05          # 15:10 candle closes at 15:15
    day = Day(date(2026, 12, 2), s, "NO_POSITION", read_opening(s, 26000.0, 3, 0.002),
              prev_close=26000.0, official_close=26102.1)
    r = day_returns(day)
    assert r["first_30m"] == pytest.approx(100 * (26100 / 26000 - 1))
    assert r["open_30m"] == pytest.approx(100 * (26100 / s.loc[0, "open"] - 1))
    assert r["mid_1415"] == pytest.approx(100 * (26050 / 26000 - 1))
    assert r["last_30m"] == pytest.approx(100 * (26076.05 / 26050 - 1))
    assert r["to_official"] == pytest.approx(100 * (26102.1 / 26050 - 1))


def test_trades_go_with_the_predictor_and_respect_the_threshold():
    rng = np.random.default_rng(0)
    n = 200
    x = rng.normal(0, 0.5, n)
    table = pd.DataFrame(dict(
        trade_date=[date(2025, 1, 1)] * n, prediction="NO_POSITION",
        first_30m=x, open_30m=x, mid_1415=x, last_30m=0.2 * x + rng.normal(0, 0.05, n),
        to_official=0.2 * x, range_30m=np.abs(x)))
    res = analyse(table, date(2025, 12, 31), 0.0002)
    row = res[(res.group == "all") & (res["sample"] == "train") & (res.predictor == "first_30m")
              & (res.outcome == "last_30m") & (res.threshold == 0.5)].iloc[0]
    assert row["slope"] == pytest.approx(0.2, abs=0.02) and row["slope_t"] > 10
    assert row["trades"] == int((np.abs(x) >= 0.5).sum()) and row["hit_pct"] > 90
    assert row["avg_net"] == pytest.approx(row["avg_gross"] - 0.02)
