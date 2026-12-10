"""Spec section 9 checks for the gap-surprise processed table, on synthetic inputs."""
from datetime import date, timedelta

import numpy as np
import pandas as pd

from technical_analysis_service.research.gap_surprise.data import RawInputs
from technical_analysis_service.research.gap_surprise.processed import build_daily_table

# Indian sessions: Fri 2024-03-08 is a holiday (Mahashivratri), US DST starts Sun 2024-03-10.
DAYS = [date(2024, 3, 4), date(2024, 3, 5), date(2024, 3, 6), date(2024, 3, 7),
        date(2024, 3, 11), date(2024, 3, 12), date(2024, 3, 13)]


def _raw() -> RawInputs:
    span = [date(2024, 2, 20) + timedelta(days=i) for i in range(30)]
    calendar = pd.DataFrame({
        "calendar_date": span,
        "is_trading_day": [d in DAYS for d in span],
        "is_weekly_expiry": [d == date(2024, 3, 7) for d in span],
        "is_monthly_expiry": False,
        "is_special_session": False,
    })
    nifty = pd.DataFrame({"trade_date": DAYS, "open": np.linspace(100, 106, 7), "high": 110.0,
                          "low": 90.0, "close": np.linspace(101, 107, 7)})
    us_days = [d for d in span if d.weekday() < 5]
    rows = []
    for i, d in enumerate(us_days):
        rows += [{"index_code": code, "trade_date": d, "open": 100.0 + i, "close": 100.5 + i}
                 for code in ("SP500", "NASDAQ")]
        if d.weekday() < 5:
            rows += [{"index_code": code, "trade_date": d, "open": 50.0 + i, "close": 49.0 + i}
                     for code in ("NIKKEI225", "KOSPI", "HANG_SENG")]
    macro = pd.DataFrame({"factor_date": span, "india_vix": 14.0,
                          "brent_close": np.linspace(80, 82, 30), "usdinr_close": 83.0,
                          "us10y_level": 4.2, "us_vix_close": 15.0})
    gift = pd.DataFrame({"trade_date": DAYS, "gift_1530": np.linspace(101, 107, 7),
                         "gift_0855": np.linspace(100.2, 106.2, 7)})
    return RawInputs(calendar, nifty, pd.DataFrame(), pd.DataFrame(rows), macro, gift)


def test_no_input_is_timestamped_after_the_cutoff():
    daily = build_daily_table(_raw())
    assert daily["cutoff_ok"].all()
    stamps = [c for c in daily.columns if c.endswith("_input_ist")]
    for col in stamps:
        ok = daily[col].isna() | (daily[col] <= daily["cutoff_ist"])
        assert ok.all(), col


def test_changing_data_after_day_t_leaves_day_t_unchanged():
    t = date(2024, 3, 7)
    base = build_daily_table(_raw()).set_index("trade_date").loc[t]
    raw = _raw()
    later = lambda f, col: f[col] > t  # noqa: E731
    raw.nifty_daily.loc[later(raw.nifty_daily, "trade_date"), ["open", "close"]] *= 1.5
    raw.global_daily.loc[later(raw.global_daily, "trade_date"), ["open", "close"]] *= 1.5
    raw.macro.loc[raw.macro["factor_date"] >= t, ["brent_close", "usdinr_close", "us_vix_close"]] *= 1.5
    raw.gift.loc[later(raw.gift, "trade_date"), ["gift_1530", "gift_0855"]] *= 1.5
    changed = build_daily_table(raw).set_index("trade_date").loc[t]
    for col in ("actual_gap", "sp500_ret", "asia_avg_ret", "brent_chg", "usdinr_chg", "us_vix_chg", "gift_ret"):
        assert np.isclose(base[col], changed[col]), col


def test_indian_holiday_window_spans_two_us_sessions_and_dst_shift():
    daily = build_daily_table(_raw()).set_index("trade_date")
    # Mon 03-11: window from Thu 03-07 15:30 IST covers US Thu 03-07 and Fri 03-08 sessions.
    assert daily.loc[date(2024, 3, 11), "sp500_sessions"] == 2
    # US close 16:00 New York is 02:30 IST before DST and 01:30 IST after it.
    assert str(daily.loc[date(2024, 3, 11), "sp500_input_ist"].time()) == "02:30:00"  # Fri 03-08 session
    assert str(daily.loc[date(2024, 3, 12), "sp500_input_ist"].time()) == "01:30:00"


def test_asia_uses_todays_open_against_previous_close_never_todays_close():
    daily = build_daily_table(_raw()).set_index("trade_date")
    row = daily.loc[date(2024, 3, 5)]
    # Synthetic: open(d) = 50 + i, close(d-1) = 49 + (i-1) -> open / prev close - 1 = 2/(48+i)
    assert row["nikkei225_ret"] > 0
    assert str(row["nikkei225_input_ist"].time()) == "05:30:00"
    assert str(row["hang_seng_input_ist"].time()) == "07:00:00"


def test_build_is_deterministic():
    a, b = build_daily_table(_raw()), build_daily_table(_raw())
    pd.testing.assert_frame_equal(a, b)
