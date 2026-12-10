from datetime import date, datetime, timedelta, timezone

from technical_analysis_service.scripts.backfill_NIFTY.backfill_gift_nifty_1530_0855 import extract_slots
from technical_analysis_service.scripts.Common import build_trading_calendar as cal


def weekdays(start, end, holidays=(), extra=()):
    days, d = set(), start
    while d <= end:
        if d.weekday() < 5 and d not in holidays:
            days.add(d)
        d += timedelta(days=1)
    return days | set(extra)


def test_weekly_expiry_is_thursday_before_sept_2025_and_tuesday_after():
    td = weekdays(date(2025, 8, 18), date(2025, 9, 12))
    got = sorted(cal.weekly_expiries(date(2025, 8, 18), date(2025, 9, 12), td))
    assert got == [date(2025, 8, 21), date(2025, 8, 28), date(2025, 9, 2), date(2025, 9, 9)]


def test_holiday_expiry_moves_to_previous_regular_session_not_a_muhurat_session():
    # Diwali 2025: Tue 21 Oct is a holiday with a Muhurat session -> expiry Mon 20 Oct.
    td = weekdays(date(2025, 10, 13), date(2025, 10, 24), holidays={date(2025, 10, 21)}, extra={date(2025, 10, 21)})
    assert cal.is_special_session(date(2025, 10, 21), td)
    assert date(2025, 10, 20) in cal.weekly_expiries(date(2025, 10, 13), date(2025, 10, 24), td)
    assert date(2025, 10, 21) not in cal.weekly_expiries(date(2025, 10, 13), date(2025, 10, 24), td)


def test_monthly_expiry_is_last_expiry_weekday_with_holiday_shift():
    td = weekdays(date(2026, 11, 1), date(2026, 11, 30), holidays={date(2026, 11, 24)})
    assert cal.monthly_expiries(date(2026, 11, 1), date(2026, 11, 30), td) == {date(2026, 11, 23)}
    td = weekdays(date(2024, 2, 1), date(2024, 2, 29))
    assert cal.monthly_expiries(date(2024, 2, 1), date(2024, 2, 29), td) == {date(2024, 2, 29)}


def test_weekend_trading_day_is_special_and_never_an_expiry():
    td = weekdays(date(2024, 1, 15), date(2024, 1, 26), holidays={date(2024, 1, 22)}, extra={date(2024, 1, 20)})
    assert cal.is_special_session(date(2024, 1, 20), td)
    rows = cal.build_rows(date(2024, 1, 15), date(2024, 1, 26), td, {})
    flags = {r["calendar_date"]: r for r in rows}
    assert flags[date(2024, 1, 20)]["is_trading_day"] and not flags[date(2024, 1, 20)]["is_weekly_expiry"]
    assert flags[date(2024, 1, 25)]["is_weekly_expiry"]


def test_gift_slots_pick_the_1525_and_0850_candle_closes_on_trading_days_only():
    ist = timezone(timedelta(hours=5, minutes=30))
    def c(day, hh, mm, close):
        return {"date": datetime(2026, 12, day, hh, mm, tzinfo=ist), "close": close}
    candles = [c(7, 8, 45, 1), c(7, 8, 50, 2), c(7, 15, 20, 3), c(7, 15, 25, 4), c(6, 8, 50, 9)]
    assert extract_slots(candles, {date(2026, 12, 7)}) == {date(2026, 12, 7): {"gift_0855": 2.0, "gift_1530": 4.0}}
