from datetime import date, datetime, time as dtime

from technical_analysis_service.scheduled_jobs import JOBS
from technical_analysis_service.scripts.daily_NIFTY import daily_NIFTYGift_snapshot as gift


def candle(day, hh, mm, close):
    return {"date": datetime.combine(day, dtime(hh, mm)), "open": close - 1, "high": close + 1,
            "low": close - 2, "close": close}


class FakeKite:
    """Returns candles only when the request ends at a midnight, like Kite for the latest NSEIX day."""

    def __init__(self, candles, empty_calls=0):
        self.candles, self.empty_calls, self.requests = candles, empty_calls, []

    def historical_data(self, token, from_dt, to_dt, **kwargs):
        self.requests.append((from_dt, to_dt))
        if len(self.requests) <= self.empty_calls or to_dt.time() != dtime(0, 0):
            return []
        return [c for c in self.candles if from_dt <= c["date"] < to_dt]


class FakeKiteClient:
    def __init__(self, kite):
        self.kite = kite


class FakeDb:
    def __init__(self):
        self.full, self.pre, self.close = [], [], []

    def upsert_gift_nifty_full(self, rows):
        self.full.extend(rows)
        return len(rows)

    def upsert_gift_nifty_0910(self, rows):
        self.pre.extend(rows)
        return len(rows)

    def upsert_gift_nifty_1515(self, rows):
        self.close.extend(rows)
        return len(rows)


D1, D2 = date(2026, 12, 9), date(2026, 12, 10)


def test_day_window_ends_at_the_midnight_after_the_last_day():
    assert gift._day_window(D1, D2) == (datetime(2026, 12, 9), datetime(2026, 12, 11))


def test_fetch_candle_retries_until_the_candle_is_published():
    kite = FakeKite([candle(D2, 15, 10, 26000)], empty_calls=2)
    waits = []
    got = gift._fetch_candle(FakeKiteClient(kite), D2, gift.CLOSE_CANDLE_TIME, attempts=5,
                             wait_seconds=30, sleep=waits.append)
    assert got["close"] == 26000
    assert waits == [30, 30] and len(kite.requests) == 3


def test_fetch_candle_gives_up_after_the_last_attempt():
    kite = FakeKite([], empty_calls=0)
    waits = []
    assert gift._fetch_candle(FakeKiteClient(kite), D2, gift.CLOSE_CANDLE_TIME, attempts=3,
                              wait_seconds=1, sleep=waits.append) is None
    assert len(kite.requests) == 3 and len(waits) == 2


def test_run_close_saves_gift_1515_for_the_latest_day(monkeypatch):
    monkeypatch.setattr(gift.time, "sleep", lambda s: None)
    kite = FakeKite([candle(D2, 15, 5, 25990), candle(D2, 15, 10, 26000), candle(D2, 15, 15, 26010)])
    db = FakeDb()
    result = gift.run_close(db, FakeKiteClient(kite), D2)
    assert result["status"] == "ok" and db.close[0][:2] == (D2, 26000.0)


def test_backfill_extracts_all_three_snapshots_including_the_last_day():
    candles = []
    for d in (D1, D2):
        candles += [candle(d, 9, 5, 100), candle(d, 9, 15, 200), candle(d, 15, 10, 300)]
    kite = FakeKite(candles)
    db = FakeDb()
    result = gift.run_backfill(db, FakeKiteClient(kite), D1, D2)
    assert result["gift_1515_rows"] == 2 and result["gift_0910_rows"] == 2
    assert [(r[0], r[4], r[5]) for r in db.full] == [(D1, 200.0, 300.0), (D2, 200.0, 300.0)]


def test_gift_close_runs_after_its_candle_has_completed():
    earliest = JOBS["gift-close"][3]
    assert earliest >= "15:20"
