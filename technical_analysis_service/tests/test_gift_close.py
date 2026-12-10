from datetime import date, datetime
from unittest.mock import Mock, patch

from technical_analysis_service.scripts.daily_NIFTY import daily_NIFTYGift_snapshot as gift

DAY = date(2026, 12, 10)


def _candle(day=DAY, close=25837.0):
    return {"date": datetime(day.year, day.month, day.day, 15, 10), "close": close}


def test_close_retries_until_the_forming_candle_is_available():
    db, sleeps = Mock(), []
    with patch.object(gift, "_fetch_candles", side_effect=[[], [], [_candle()]]):
        result = gift.run_close(db, Mock(), DAY, attempts=5, retry_seconds=45, sleep=sleeps.append)
    assert result["status"] == "ok" and result["gift_1515"] == 25837.0
    assert sleeps == [45, 45]
    assert db.upsert_gift_nifty_1515.call_args.args[0][0][:2] == (DAY, 25837.0)


def test_close_reports_missing_after_the_last_attempt_without_writing():
    db, sleeps = Mock(), []
    with patch.object(gift, "_fetch_candles", return_value=[]):
        result = gift.run_close(db, Mock(), DAY, attempts=3, retry_seconds=1, sleep=sleeps.append)
    assert result["status"] == "missing" and len(sleeps) == 2
    db.upsert_gift_nifty_1515.assert_not_called()


def test_pre_open_repairs_only_past_sessions_missing_gift_1515():
    db = Mock()
    missing = [date(2026, 12, 8), date(2026, 12, 9)]
    def candles(_kc, start, _end):
        return [_candle(start.date(), 26000.0)] if start.date() == date(2026, 12, 9) else []
    with patch.object(gift, "_sessions_missing_gift_1515", return_value=missing) as query, \
         patch.object(gift, "_fetch_candles", side_effect=candles):
        result = gift.repair_missing_gift_1515(db, Mock(), date(2026, 12, 11))
    assert query.call_args.args[1:] == (date(2026, 12, 4), date(2026, 12, 10))
    assert result == {"missing": ["2026-12-08", "2026-12-09"], "repaired": ["2026-12-09"]}
    assert db.upsert_gift_nifty_1515.call_count == 1
