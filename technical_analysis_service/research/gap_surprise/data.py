"""Read-only loaders for the raw inputs stored by the production data jobs."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.client_factory import get_database_client
from technical_analysis_service.research.gap_surprise import config as cfg


@dataclass
class RawInputs:
    calendar: pd.DataFrame      # calendar_date, is_trading_day, is_weekly_expiry, is_monthly_expiry, is_special_session
    nifty_daily: pd.DataFrame   # trade_date, open, high, low, close
    candles: pd.DataFrame       # trade_date, candle_time, open, high, low, close
    global_daily: pd.DataFrame  # index_code, trade_date, open, close
    macro: pd.DataFrame         # factor_date, india_vix, brent_close, usdinr_close, us10y_level, us_vix_close
    gift: pd.DataFrame          # trade_date, gift_1530, gift_0855


def _frame(cur, sql: str, params: tuple = ()) -> pd.DataFrame:
    cur.execute(sql, params)
    return pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])


def load_raw_inputs() -> RawInputs:
    db = get_database_client(get_settings())
    db.connect()
    try:
        cur = db.conn.cursor()
        start = cfg.STUDY_START
        indexes = tuple(cfg.US_INDEXES) + tuple(cfg.ASIA_INDEXES)
        raw = RawInputs(
            calendar=_frame(cur, '''SELECT calendar_date, is_trading_day, is_weekly_expiry, is_monthly_expiry,
                                           is_special_session
                                    FROM "TradingCalendar" WHERE exchange = 'NSE' AND calendar_date >= %s
                                    ORDER BY calendar_date''', (start,)),
            nifty_daily=_frame(cur, '''SELECT trade_date, open_price AS open, high_price AS high,
                                              low_price AS low, close_price AS close
                                       FROM "UnderlyingSnapshot" WHERE underlying = 'NIFTY' AND trade_date >= %s
                                       ORDER BY trade_date''', (start,)),
            candles=_frame(cur, '''SELECT trade_date, candle_time, open_price AS open, high_price AS high,
                                          low_price AS low, close_price AS close
                                   FROM "UnderlyingCandle5m" WHERE underlying = 'NIFTY' AND trade_date >= %s
                                   ORDER BY candle_time''', (cfg.CANDLE_START,)),
            global_daily=_frame(cur, '''SELECT index_code, trade_date, open_price AS open, close_price AS close
                                        FROM "GlobalIndexOhlc"
                                        WHERE source = 'yfinance_1d' AND index_code IN %s AND trade_date >= %s
                                        ORDER BY index_code, trade_date''', (indexes, start)),
            macro=_frame(cur, '''SELECT factor_date, india_vix, brent_close, usdinr_close, us10y_level, us_vix_close
                                 FROM "MacroFactorDaily" WHERE factor_date >= %s ORDER BY factor_date''',
                         (start - pd.Timedelta(days=30),)),
            gift=_frame(cur, '''SELECT trade_date, gift_1530, gift_0855 FROM "GiftNiftySnapshot"
                                WHERE trade_date >= %s ORDER BY trade_date''', (start,)),
        )
    finally:
        db.close()
    for frame in (raw.nifty_daily, raw.candles, raw.global_daily, raw.macro, raw.gift):
        for col in frame.columns:
            if col not in ("trade_date", "factor_date", "candle_time", "index_code"):
                frame[col] = pd.to_numeric(frame[col], errors="coerce")
    raw.candles["candle_time"] = pd.to_datetime(raw.candles["candle_time"])
    return raw


def load_duplicate_counts() -> dict[str, int]:
    """Rows sharing a natural key in each raw table (should all be zero)."""
    checks = {
        "UnderlyingSnapshot (underlying, trade_date)":
            '''SELECT COUNT(*) FROM (SELECT 1 FROM "UnderlyingSnapshot" GROUP BY underlying, trade_date
               HAVING COUNT(*) > 1) d''',
        "UnderlyingCandle5m (underlying, candle_time)":
            '''SELECT COUNT(*) FROM (SELECT 1 FROM "UnderlyingCandle5m" GROUP BY underlying, candle_time
               HAVING COUNT(*) > 1) d''',
        "GlobalIndexOhlc (index_code, trade_date, source)":
            '''SELECT COUNT(*) FROM (SELECT 1 FROM "GlobalIndexOhlc" GROUP BY index_code, trade_date, source
               HAVING COUNT(*) > 1) d''',
        "MacroFactorDaily (factor_date)":
            '''SELECT COUNT(*) FROM (SELECT 1 FROM "MacroFactorDaily" GROUP BY factor_date HAVING COUNT(*) > 1) d''',
        "GiftNiftySnapshot (trade_date)":
            '''SELECT COUNT(*) FROM (SELECT 1 FROM "GiftNiftySnapshot" GROUP BY trade_date HAVING COUNT(*) > 1) d''',
        "TradingCalendar (calendar_date, exchange)":
            '''SELECT COUNT(*) FROM (SELECT 1 FROM "TradingCalendar" GROUP BY calendar_date, exchange
               HAVING COUNT(*) > 1) d''',
    }
    db = get_database_client(get_settings())
    db.connect()
    try:
        cur = db.conn.cursor()
        out = {}
        for name, sql in checks.items():
            cur.execute(sql)
            out[name] = int(cur.fetchone()[0])
        return out
    finally:
        db.close()
