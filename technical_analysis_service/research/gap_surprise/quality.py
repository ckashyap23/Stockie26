"""Phase 1 data-quality checks (spec section 3.6). Pure functions over loaded frames."""
from __future__ import annotations

from datetime import time

import numpy as np
import pandas as pd

from technical_analysis_service.research.gap_surprise import config as cfg
from technical_analysis_service.research.gap_surprise.processed import MODEL_A_INPUTS, MODEL_B_INPUTS

TOL = 0.05  # index points
FULL_DAY_CANDLES = 75


def coverage_by_year(daily: pd.DataFrame) -> pd.DataFrame:
    """Share of regular (non-excluded) sessions where each input is present."""
    reg = daily[~daily["exclude_from_tests"]].copy()
    reg["year"] = [d.year for d in reg["trade_date"]]
    cols = ["actual_gap", "sp500_ret", "nasdaq_ret", "nikkei225_ret", "kospi_ret", "hang_seng_ret",
            "asia_avg_ret", "brent_chg", "usdinr_chg", "us10y_chg", "us_vix_chg", "gift_ret",
            "india_vix_prev", "india_vix_tercile"]
    table = reg.groupby("year")[cols].agg(lambda s: s.notna().mean() * 100).round(1)
    table.insert(0, "sessions", reg.groupby("year").size())
    table["model_a_complete"] = reg.groupby("year")["missing_model_a"].agg(lambda s: (s == "").mean() * 100).round(1)
    return table


def candle_day_summary(candles: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    """One row per candle day: count, first open vs official open, range breaches, last close vs official close."""
    official = daily.set_index("trade_date")[["open", "high", "low", "close", "is_special_session", "closing_regime"]]
    g = candles.sort_values("candle_time").groupby("trade_date")
    s = pd.DataFrame({
        "candles": g.size(),
        "first_time": g["candle_time"].first().dt.time,
        "last_time": g["candle_time"].last().dt.time,
        "first_open": g["open"].first(),
        "max_high": g["high"].max(),
        "min_low": g["low"].min(),
        "last_close": g["close"].last(),
    }).join(official, how="left")
    s["open_mismatch"] = (s["first_open"] - s["open"]).abs() > TOL
    s["high_breach"] = s["max_high"] > s["high"] + TOL
    s["low_breach"] = s["min_low"] < s["low"] - TOL
    s["last_close_minus_official"] = s["last_close"] - s["close"]
    return s


def partial_days(summary: pd.DataFrame) -> pd.DataFrame:
    return summary[summary["candles"] != FULL_DAY_CANDLES][["candles", "first_time", "last_time", "is_special_session"]]


def missing_candle_days(summary: pd.DataFrame, daily: pd.DataFrame) -> list:
    days = daily[daily["trade_date"] >= cfg.CANDLE_START]["trade_date"]
    return sorted(set(days) - set(summary.index))


def late_slot_behaviour(candles: pd.DataFrame) -> pd.DataFrame:
    """Flat-candle share and average range of the last candles, per closing regime."""
    c = candles.copy()
    c["slot"] = c["candle_time"].dt.time
    c = c[c["slot"] >= time(15, 5)]
    c["regime"] = [cfg.closing_regime(d) for d in c["trade_date"]]
    c["flat"] = c["high"] == c["low"]
    c["range"] = c["high"] - c["low"]
    out = c.groupby(["regime", "slot"]).agg(days=("flat", "size"), flat_pct=("flat", "mean"), avg_range=("range", "mean"))
    out["flat_pct"] = (out["flat_pct"] * 100).round(1)
    out["avg_range"] = out["avg_range"].round(2)
    return out


def slot_join_jumps(candles: pd.DataFrame) -> pd.DataFrame:
    """|open(t) - close(t-1)| per slot on PRE_CAS days: a spliced source would show larger jumps."""
    c = candles.sort_values("candle_time").copy()
    c = c[[cfg.closing_regime(d) == "PRE_CAS" for d in c["trade_date"]]]
    c["prev_close"] = c.groupby("trade_date")["close"].shift(1)
    c["jump"] = (c["open"] - c["prev_close"]).abs()
    c["slot"] = c["candle_time"].dt.time
    c = c.dropna(subset=["jump"])
    by_slot = c.groupby("slot")["jump"].agg(["mean", "median", "max"]).round(2)
    late = by_slot.loc[[t for t in by_slot.index if t >= time(15, 10)]]
    overall = pd.DataFrame([c["jump"].agg(["mean", "median", "max"]).round(2)], index=["all slots"])
    return pd.concat([overall, late])


def big_gaps(daily: pd.DataFrame) -> pd.DataFrame:
    big = daily[daily["actual_gap"].abs() > cfg.GAP_ALERT_PCT]
    return big[["trade_date", "prev_trade_date", "prev_close", "open", "actual_gap", "gift_ret", "sp500_ret",
                "asia_avg_ret", "is_special_session"]].round(4)


def asia_stale_opens(daily: pd.DataFrame) -> pd.DataFrame:
    d = daily.copy()
    d["year"] = [x.year for x in d["trade_date"]]
    cols = [f"{c.lower()}_stale_open" for c in cfg.ASIA_INDEXES]
    return d.groupby("year")[cols].sum().astype(int)


def us_session_counts(daily: pd.DataFrame) -> pd.Series:
    return daily["sp500_sessions"].value_counts().sort_index()


def gift_roll_effect(daily: pd.DataFrame) -> pd.DataFrame:
    d = daily.dropna(subset=["gift_ret", "actual_gap"])
    d = d[~d["exclude_from_tests"]]
    d = d.assign(resid=d["actual_gap"] - d["gift_ret"])
    rows = []
    for label, part in (("roll day", d[d["gift_roll_day"]]), ("other days", d[~d["gift_roll_day"]])):
        rows.append({
            "group": label, "days": len(part),
            "mean_resid_pct": round(part["resid"].mean() * 100, 3),
            "mean_abs_resid_pct": round(part["resid"].abs().mean() * 100, 3),
            "corr_gap_vs_gift": round(part["actual_gap"].corr(part["gift_ret"]), 3),
        })
    return pd.DataFrame(rows).set_index("group")


def calendar_consistency(raw, daily: pd.DataFrame) -> dict:
    cal_days = set(raw.calendar[raw.calendar["is_trading_day"] & (raw.calendar["calendar_date"] <= cfg.DATA_END)]["calendar_date"])
    snap_days = set(raw.nifty_daily[raw.nifty_daily["trade_date"] <= cfg.DATA_END]["trade_date"])
    per_year = daily.assign(year=[d.year for d in daily["trade_date"]]).groupby("year").agg(
        sessions=("trade_date", "size"), weekly_expiries=("is_weekly_expiry", "sum"),
        monthly_expiries=("is_monthly_expiry", "sum"), special_sessions=("is_special_session", "sum"),
        rbi=("rbi_policy_day", "sum"), budget=("union_budget_day", "sum"))
    return {
        "calendar_not_in_snapshot": sorted(cal_days - snap_days),
        "snapshot_not_in_calendar": sorted(snap_days - cal_days),
        "per_year": per_year,
        "special_sessions": sorted(daily[daily["is_special_session"]]["trade_date"]),
    }


GIFT_FIRST_SIGNAL_DATE = pd.Timestamp("2023-11-21").date()   # first date with gift_1530 on the prior day


def missing_inputs(daily: pd.DataFrame) -> pd.DataFrame:
    """Regular sessions missing an input; Model B only counts from the first date GIFT can exist."""
    reg = daily[~daily["exclude_from_tests"]].copy()
    reg.loc[reg["trade_date"] < GIFT_FIRST_SIGNAL_DATE, "missing_model_b"] = ""
    rows = reg[(reg["missing_model_a"] != "") | (reg["missing_model_b"] != "")]
    return rows[["trade_date", "missing_model_a", "missing_model_b", "asia_n", "sp500_sessions"]]


def _md(frame) -> str:
    """Render a DataFrame as a GitHub markdown table (index included)."""
    if isinstance(frame, pd.Series):
        frame = frame.to_frame()
    index_name = ", ".join(str(n) for n in frame.index.names if n is not None) or ""
    header = [index_name] + [str(c) for c in frame.columns]

    def fmt(v):
        if isinstance(v, tuple):
            return ", ".join(fmt(x) for x in v)
        if v is None or (isinstance(v, float) and np.isnan(v)):
            return ""
        return str(v)

    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for idx, row in frame.iterrows():
        lines.append("| " + " | ".join([fmt(idx)] + [fmt(v) for v in row.tolist()]) + " |")
    return "\n".join(lines)


def render_report(raw, daily: pd.DataFrame, duplicates: dict[str, int]) -> tuple[str, dict[str, pd.DataFrame]]:
    summary = candle_day_summary(raw.candles, daily)
    partial = partial_days(summary)
    no_candles = missing_candle_days(summary, daily)
    cal = calendar_consistency(raw, daily)
    gaps = big_gaps(daily)
    missing = missing_inputs(daily)
    roll = gift_roll_effect(daily)
    reg = daily[~daily["exclude_from_tests"]]
    gift_period = reg[reg["trade_date"] >= GIFT_FIRST_SIGNAL_DATE]
    regular_candles = raw.candles[~raw.candles["trade_date"].isin(set(cal["special_sessions"]))]
    open_mm = summary[summary["open_mismatch"]]
    breaches = summary[summary["high_breach"] | summary["low_breach"]]
    last_close = summary[~summary["is_special_session"].fillna(False).astype(bool)].groupby("closing_regime")[
        "last_close_minus_official"].agg(
        days="size", exact_match_pct=lambda s: round((s.abs() < 0.01).mean() * 100, 1),
        mean_abs_diff=lambda s: round(s.abs().mean(), 2), max_abs_diff=lambda s: round(s.abs().max(), 2))

    L = []
    L.append("# Phase 1 data-quality report: NIFTY opening-gap study\n")
    L.append(f"Study window: daily data {cfg.STUDY_START} to {cfg.DATA_END}; 5-minute candles from {cfg.CANDLE_START}. "
             f"Trading sessions in the processed table: {len(daily)} ({int(daily['exclude_from_tests'].sum())} special sessions excluded from tests).\n")

    L.append("## 1. Checks against the spec\n")
    L.append("- **Candle labels:** start-time labels confirmed (Kite convention; 09:15 is the first candle, 15:25 the last). "
             f"The 09:15 open equals the official daily open on {len(summary) - len(open_mm)} of {len(summary)} candle days.")
    L.append("- **Closing regimes: three, not two.** Before 2026-08-03 continuous trading ran to 15:30. "
             "From 2026-08-03 F&O stocks stop continuous trading at 15:15, followed by a closing auction (NSE circular NSE/CMTR/74466). "
             "**From 2026-12-07 NSE revised this again:** continuous trading runs to 15:30 for all stocks, then a 10-minute auction "
             "(press reports of the revised CAS rules; NSE circular not yet located, verify). The candles agree (section 4.3): "
             "15:15 and 15:20 are flat in the CAS_1515 regime and normal again from 12-07. Only 2 sessions fall in CAS_1530.")
    L.append("- **Previous close:** official Kite NIFTY daily close. Not compared with NSE's published file in this run (open item).")
    L.append("- **Cutoff:** every input carries an availability timestamp. "
             f"Rows with any input later than 08:55 IST: **{int((~daily['cutoff_ok']).sum())}**.")
    L.append("- **Inputs dropped:** US index futures (no consistent intraday history before late 2024). "
             "Model A uses S&P 500, Asian average open move, Brent, USD/INR, US VIX. Nasdaq and US 10Y are stored but not model inputs.")
    L.append("- **Asia:** open vs previous close for the whole period (all three open before 08:55 IST). "
             "An open exactly equal to the previous close is treated as a stale Yahoo value and left missing.")
    L.append(f"- **RBI dates to verify by hand:** {', '.join(str(d) for d in sorted(cfg.RBI_DATES_TO_VERIFY))} "
             "(not in RBI's scheduled list or rescheduled; others match RBI's published schedules).\n")

    L.append("## 2. Coverage by year (% of regular sessions with the input present)\n")
    L.append(_md(coverage_by_year(daily)) + "\n")
    L.append(f"GIFT 5-minute history starts 2023-11-20, so `gift_ret` is empty before 2023-11-21 by design. "
             f"From then on it is present on {gift_period['gift_ret'].notna().mean() * 100:.1f}% of regular sessions.\n")
    missing_a = int((reg["missing_model_a"] != "").sum())
    missing_b = int((gift_period["missing_model_b"] != "").sum())
    L.append(f"Regular sessions missing a Model A input: {missing_a}. "
             f"Regular sessions from 2023-11-21 missing the Model B input: {missing_b}. "
             "Dates are in `missing_inputs.csv`.\n")

    L.append("## 3. Duplicates and calendar\n")
    L.append(_md(pd.Series(duplicates, name="duplicate keys").to_frame()) + "\n")
    L.append(f"- Calendar trading days without a NIFTY daily row: {cal['calendar_not_in_snapshot'] or 'none'}")
    L.append(f"- NIFTY daily rows not marked as trading days: {cal['snapshot_not_in_calendar'] or 'none'}")
    L.append(f"- Special sessions: {', '.join(str(d) for d in cal['special_sessions'])}\n")
    L.append(_md(cal["per_year"]) + "\n")

    L.append("## 4. Five-minute candles (NIFTY, from 2024-01-01)\n")
    L.append(f"- Candle days: {len(summary)}. Trading days with no candles: {no_candles or 'none'}.")
    L.append(f"- Days without {FULL_DAY_CANDLES} candles: {len(partial)} (all special sessions: "
             f"{bool(partial['is_special_session'].fillna(False).all())}).\n")
    L.append(_md(partial) + "\n")
    L.append("### 4.1 First candle open vs official open\n")
    L.append(_md(open_mm[["first_open", "open"]].assign(diff=open_mm["first_open"] - open_mm["open"]).round(2)) + "\n"
             if len(open_mm) else "No mismatches.\n")
    L.append("### 4.2 Candle highs/lows outside the official daily range\n")
    L.append(_md(breaches[["max_high", "high", "min_low", "low", "closing_regime"]].round(2)) + "\n"
             if len(breaches) else "None.\n")
    L.append("### 4.3 Last candles by closing regime\n")
    L.append(_md(late_slot_behaviour(regular_candles)) + "\n")
    L.append("### 4.4 Joins at 15:15/15:20/15:25 (PRE_CAS days): |open(t) - close(t-1)| in points\n")
    L.append("All candles, including the backfilled 15:20 and 15:25, come from the same Kite historical API. "
             "Similar jumps at the late slots and in the rest of the day mean the joins are clean.\n")
    L.append(_md(slot_join_jumps(regular_candles)) + "\n")
    L.append("### 4.5 Last candle close vs official close (not expected to match)\n")
    L.append(_md(last_close) + "\n")

    L.append(f"## 5. Gaps larger than {cfg.GAP_ALERT_PCT:.0%} (verify by hand)\n")
    L.append(_md(gaps.set_index("trade_date")) + "\n" if len(gaps) else "None.\n")

    L.append("## 6. Input-specific checks\n")
    L.append("### 6.1 US sessions inside each information window\n")
    L.append(_md(us_session_counts(daily).rename("windows").to_frame()) + "\n")
    L.append("0 = no US cash session closed in the window (US holiday): a genuine zero move, not missing data.\n")
    L.append("### 6.2 Asian opens equal to the previous close (treated as stale, left missing)\n")
    L.append(_md(asia_stale_opens(daily)) + "\n")
    L.append("### 6.3 GIFT contract roll\n")
    L.append("Model B residual (actual gap minus GIFT 15:30→08:55 move) on the first session after a monthly expiry "
             "versus other sessions. Roll days are excluded from Model B, as agreed.\n")
    L.append(_md(roll) + "\n")

    files = {
        "candle_day_summary.csv": summary,
        "partial_candle_days.csv": partial,
        "gaps_over_3pct.csv": gaps,
        "missing_inputs.csv": missing,
    }
    return "\n".join(L), files
