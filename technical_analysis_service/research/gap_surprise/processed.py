"""Build the processed table: one row per Indian trading date, inputs aligned to the 08:55 IST cutoff.

Alignment rules (spec section 3.3):
  - Information window for date D: (15:30 IST on the previous trading day, 08:55 IST on D].
  - US cash: every full session whose 16:00 New York close falls inside the window; the move is
    first in-window session open -> last in-window session close, so it lies wholly inside the
    window. No session in the window (US holiday) is a genuine zero move, flagged by the count.
  - Asia: today's open vs the previous session close (opens are before 08:55 IST; daily closes
    are after the Indian open and are never used for D). Market closed on D -> missing for that index.
  - Brent, USD/INR, US 10Y, US VIX: the last daily value dated D-1 or earlier (final before the
    cutoff), compared with the same as-of value for the previous trading day. Stale -> missing.
  - GIFT: gift_0855(D) / gift_1530(previous trading day) - 1. Days right after a monthly expiry
    straddle the GIFT contract roll and are flagged.
Nothing is forward-filled across dates beyond the documented as-of rules; gaps stay NaN.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from technical_analysis_service.research.gap_surprise import config as cfg

MODEL_A_INPUTS = ("sp500_ret", "asia_avg_ret", "brent_chg", "usdinr_chg", "us_vix_chg")
MODEL_B_INPUTS = ("gift_ret",)


def _ist(day: date, local_time, tz) -> datetime:
    return datetime.combine(day, local_time, tzinfo=tz).astimezone(cfg.IST)


def trading_frame(calendar: pd.DataFrame, nifty_daily: pd.DataFrame, end: date = cfg.DATA_END) -> pd.DataFrame:
    cal = calendar[calendar["is_trading_day"] & (calendar["calendar_date"] <= end)].copy()
    cal = cal.rename(columns={"calendar_date": "trade_date"}).sort_values("trade_date").reset_index(drop=True)
    cal["prev_trade_date"] = cal["trade_date"].shift(1)
    cal["prev_is_monthly_expiry"] = cal["is_monthly_expiry"].shift(1, fill_value=False).astype(bool)
    daily = nifty_daily.set_index("trade_date")
    df = cal.join(daily, on="trade_date")
    df["prev_close"] = df["prev_trade_date"].map(daily["close"])
    df["actual_gap"] = df["open"] / df["prev_close"] - 1
    df["window_start_ist"] = [
        _ist(p, cfg.INDIAN_CLOSE_IST, cfg.IST) if isinstance(p, date) else pd.NaT for p in df["prev_trade_date"]
    ]
    df["cutoff_ist"] = [_ist(d, cfg.CUTOFF_IST, cfg.IST) for d in df["trade_date"]]
    return df


def us_window_moves(df: pd.DataFrame, global_daily: pd.DataFrame, index_code: str) -> pd.DataFrame:
    rows = global_daily[global_daily["index_code"] == index_code].dropna(subset=["open", "close"])
    sessions = rows.assign(close_ist=[_ist(d, cfg.US_CLOSE_LOCAL, cfg.NEW_YORK) for d in rows["trade_date"]])
    sessions = sessions.sort_values("close_ist").reset_index(drop=True)
    out = []
    for start, cutoff in zip(df["window_start_ist"], df["cutoff_ist"]):
        if pd.isna(start):
            out.append((np.nan, 0, pd.NaT))
            continue
        inside = sessions[(sessions["close_ist"] > start) & (sessions["close_ist"] <= cutoff)]
        if inside.empty:
            out.append((0.0, 0, pd.NaT))
        else:
            out.append((inside["close"].iloc[-1] / inside["open"].iloc[0] - 1, len(inside), inside["close_ist"].iloc[-1]))
    key = index_code.lower()
    return pd.DataFrame(out, columns=[f"{key}_ret", f"{key}_sessions", f"{key}_input_ist"], index=df.index)


def asia_open_moves(df: pd.DataFrame, global_daily: pd.DataFrame, index_code: str) -> pd.DataFrame:
    open_local, tz = cfg.ASIA_INDEXES[index_code]
    rows = global_daily[global_daily["index_code"] == index_code].sort_values("trade_date")
    closes = rows.dropna(subset=["close"])[["trade_date", "close"]]
    opens = rows.dropna(subset=["open"]).set_index("trade_date")["open"]
    out = []
    for day in df["trade_date"]:
        if day not in opens.index:
            out.append((np.nan, False, pd.NaT))
            continue
        earlier = closes[(closes["trade_date"] < day) & (closes["trade_date"] >= day - timedelta(days=cfg.ASIA_MAX_ANCHOR_AGE_DAYS))]
        if earlier.empty:
            out.append((np.nan, False, pd.NaT))
            continue
        anchor = earlier["close"].iloc[-1]
        stale_open = bool(opens[day] == anchor)     # Yahoo sometimes repeats the previous close as the open
        ret = np.nan if stale_open else opens[day] / anchor - 1
        out.append((ret, stale_open, _ist(day, open_local, tz)))
    key = index_code.lower()
    return pd.DataFrame(out, columns=[f"{key}_ret", f"{key}_stale_open", f"{key}_input_ist"], index=df.index)


def macro_asof_moves(df: pd.DataFrame, macro: pd.DataFrame, column: str) -> pd.DataFrame:
    local_time, tz = cfg.MACRO_SERIES[column]
    series = macro.dropna(subset=[column])[["factor_date", column]].sort_values("factor_date")
    dates = list(series["factor_date"])
    values = list(series[column])

    def asof(day):
        if not isinstance(day, date):
            return np.nan, None
        idx = np.searchsorted(np.array(dates, dtype="datetime64[D]"), np.datetime64(day - timedelta(days=1)), side="right") - 1
        if idx < 0 or (day - dates[idx]).days > cfg.MACRO_MAX_AGE_DAYS:
            return np.nan, None
        return values[idx], dates[idx]

    now = [asof(d) for d in df["trade_date"]]
    prev = [asof(d) for d in df["prev_trade_date"]]
    level = np.array([v for v, _ in now], dtype=float)
    prev_level = np.array([v for v, _ in prev], dtype=float)
    change = level - prev_level if column == "us10y_level" else level / prev_level - 1
    name = column.replace("_close", "").replace("_level", "")
    return pd.DataFrame({
        f"{name}_level": level,
        f"{name}_chg": change,
        f"{name}_asof": [d for _, d in now],
        f"{name}_input_ist": [_ist(d, local_time, tz) if d else pd.NaT for _, d in now],
    }, index=df.index)


def gift_moves(df: pd.DataFrame, gift: pd.DataFrame) -> pd.DataFrame:
    g = gift.set_index("trade_date")
    g1530_prev = df["prev_trade_date"].map(g["gift_1530"])
    g0855 = df["trade_date"].map(g["gift_0855"])
    return pd.DataFrame({
        "gift_1530_prev": g1530_prev,
        "gift_0855": g0855,
        "gift_ret": g0855 / g1530_prev - 1,
        "gift_roll_day": df["prev_is_monthly_expiry"],
        "gift_input_ist": [c if not pd.isna(v) else pd.NaT for c, v in zip(df["cutoff_ist"], g0855)],
    }, index=df.index)


def india_vix_tags(df: pd.DataFrame, macro: pd.DataFrame) -> pd.DataFrame:
    vix = macro.dropna(subset=["india_vix"]).set_index("factor_date")["india_vix"]
    prev_vix = df["prev_trade_date"].map(vix).astype(float)
    terciles = []
    history: list[float] = []
    for value in prev_vix:
        past = history[-cfg.VIX_TERCILE_LOOKBACK:]
        if np.isnan(value) or len(past) < cfg.VIX_TERCILE_LOOKBACK:
            terciles.append(np.nan)
        else:
            lo, hi = np.quantile(past, [1 / 3, 2 / 3])
            terciles.append(1 if value <= lo else 3 if value > hi else 2)
        if not np.isnan(value):
            history.append(value)
    return pd.DataFrame({"india_vix_prev": prev_vix, "india_vix_tercile": terciles}, index=df.index)


def build_daily_table(raw, end: date = cfg.DATA_END) -> pd.DataFrame:
    df = trading_frame(raw.calendar, raw.nifty_daily, end)
    parts = [df]
    parts += [us_window_moves(df, raw.global_daily, code) for code in cfg.US_INDEXES]
    asia = [asia_open_moves(df, raw.global_daily, code) for code in cfg.ASIA_INDEXES]
    parts += asia
    parts += [macro_asof_moves(df, raw.macro, col) for col in cfg.MACRO_SERIES]
    parts += [gift_moves(df, raw.gift), india_vix_tags(df, raw.macro)]
    out = pd.concat(parts, axis=1)

    asia_cols = [f"{code.lower()}_ret" for code in cfg.ASIA_INDEXES]
    out["asia_n"] = out[asia_cols].notna().sum(axis=1)
    out["asia_avg_ret"] = out[asia_cols].mean(axis=1)

    out["closing_regime"] = [cfg.closing_regime(d) for d in out["trade_date"]]
    out["rbi_policy_day"] = out["trade_date"].isin(cfg.RBI_POLICY_DAYS)
    out["union_budget_day"] = out["trade_date"].isin(cfg.UNION_BUDGET_DAYS)
    out["election_result_day"] = out["trade_date"].isin(cfg.ELECTION_RESULT_DAYS)
    # Spec 3.5: special or shortened sessions are excluded. The session after one is only tagged,
    # because its previous close (a special-session close) is still the official close.
    out["exclude_from_tests"] = out["is_special_session"].astype(bool)
    out["prev_is_special_session"] = out["is_special_session"].shift(1, fill_value=False).astype(bool)

    input_ts = [c for c in out.columns if c.endswith("_input_ist")]
    out["max_input_ist"] = out[input_ts].max(axis=1)
    out["cutoff_ok"] = out["max_input_ist"].isna() | (out["max_input_ist"] <= out["cutoff_ist"])
    out["missing_model_a"] = out[list(MODEL_A_INPUTS)].isna().apply(
        lambda r: ",".join(c for c, m in r.items() if m), axis=1)
    out["missing_model_b"] = out[list(MODEL_B_INPUTS)].isna().apply(
        lambda r: ",".join(c for c, m in r.items() if m), axis=1)
    return out
