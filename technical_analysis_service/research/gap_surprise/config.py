"""Fixed constants for the gap-surprise study. Change only with a written reason."""
from __future__ import annotations

from datetime import date, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
NEW_YORK = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")

STUDY_START = date(2022, 1, 1)
CANDLE_START = date(2024, 1, 1)          # 5m history used by the study (no older candles)
DATA_END = date(2026, 12, 8)

CUTOFF_IST = time(8, 55)                 # no signal input may be later than this
INDIAN_CLOSE_IST = time(15, 30)          # information window starts at the previous close

# Closing-session regimes, verified against NSE circulars / press reports (see quality report).
#   PRE_CAS   : continuous trading to 15:30.
#   CAS_1515  : F&O stocks stop continuous trading at 15:15, closing auction 15:15-15:35.
#   CAS_1530  : continuous trading to 15:30 for all stocks again, 10-minute auction after.
CAS_1515_START = date(2026, 8, 3)
CAS_1530_START = date(2026, 12, 7)


def closing_regime(day: date) -> str:
    if day >= CAS_1530_START:
        return "CAS_1530"
    if day >= CAS_1515_START:
        return "CAS_1515"
    return "PRE_CAS"


# Inputs. Yahoo symbols are stored by the existing loaders in GlobalIndexOhlc / MacroFactorDaily.
US_INDEXES = ("SP500", "NASDAQ")
US_CLOSE_LOCAL = time(16, 0)             # NYSE close, America/New_York
ASIA_INDEXES = {                          # index_code -> (local open, timezone)
    "NIKKEI225": (time(9, 0), ZoneInfo("Asia/Tokyo")),
    "KOSPI": (time(9, 0), ZoneInfo("Asia/Seoul")),
    "HANG_SENG": (time(9, 30), ZoneInfo("Asia/Hong_Kong")),
}
ASIA_MAX_ANCHOR_AGE_DAYS = 7
# MacroFactorDaily column -> (local time the daily value is final on its bar date, timezone).
# Conservative publication times; any bar dated D-1 or earlier is final before 08:55 IST on D.
MACRO_SERIES = {
    "brent_close": (time(17, 0), NEW_YORK),
    "usdinr_close": (time(23, 59), LONDON),
    "us10y_level": (time(17, 0), NEW_YORK),
    "us_vix_close": (time(17, 0), NEW_YORK),
}
MACRO_MAX_AGE_DAYS = 5

GAP_ALERT_PCT = 0.03                     # gaps larger than this are listed for a hand check
VIX_TERCILE_LOOKBACK = 250

# Event tags (impact date = Indian session on which the event lands).
# RBI MPC decision days: last meeting day per RBI published schedules (FY22-23 .. FY26-27),
# plus the Feb 10 2022 decision and the unscheduled May 4 2022 hike (verify manually).
RBI_POLICY_DAYS = frozenset({
    date(2022, 2, 10), date(2022, 4, 8), date(2022, 5, 4), date(2022, 6, 8), date(2022, 8, 5),
    date(2022, 9, 30), date(2022, 12, 7),
    date(2023, 2, 8), date(2023, 4, 6), date(2023, 6, 8), date(2023, 8, 10), date(2023, 10, 6),
    date(2023, 12, 8),
    date(2024, 2, 8), date(2024, 4, 5), date(2024, 6, 7), date(2024, 8, 8), date(2024, 10, 9),
    date(2024, 12, 6),
    date(2025, 2, 7), date(2025, 4, 9), date(2025, 6, 6), date(2025, 8, 6), date(2025, 10, 1),
    date(2025, 12, 5),
    date(2026, 2, 6), date(2026, 4, 8), date(2026, 6, 5), date(2026, 8, 5), date(2026, 10, 7),
    date(2026, 12, 4),
})
RBI_DATES_TO_VERIFY = frozenset({date(2022, 2, 10), date(2022, 5, 4), date(2022, 8, 5)})
UNION_BUDGET_DAYS = frozenset({
    date(2022, 2, 1), date(2023, 2, 1), date(2024, 2, 1), date(2024, 7, 23),
    date(2025, 2, 1), date(2026, 2, 1),
})
ELECTION_RESULT_DAYS = frozenset({date(2024, 6, 4)})
