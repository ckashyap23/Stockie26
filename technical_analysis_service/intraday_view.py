"""Read-only views of intraday_analysis_service paper trades for the dashboard.

The intraday service writes one "IntradayPaperTrade" row per strategy and trading day,
including days it skipped. This module only reads that table with SQL; it never
imports intraday_analysis_service code, so the two services stay independent.
"""
from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

TABLE = '"IntradayPaperTrade"'

# Status groups as written by intraday_analysis_service.
TRADED_STATUSES = ("OPEN", "CLOSED")
SKIPPED_PREFIX = "SKIPPED_"
STATUS_FILTERS = {
    "": "All days",
    "TRADED": "Traded (open or closed)",
    "OPEN": "Open",
    "CLOSED": "Closed",
    "PLANNED": "Planned",
    "SKIPPED": "Skipped",
    "FAILED": "Failed or no data",
}

# Hover text for strategy names; the backtest reference is fixed text because the
# backtest outputs are local files the dashboard host does not have.
INTRADAY_STRATEGY_DEFINITIONS: dict[str, str] = {
    "IntradayMomentum": (
        "Type: INTRADAY (paper only)\n"
        "Direction: CALL or PUT\n"
        "09:46: on a NO_POSITION day that is not an expiry day, if NIFTY moved at least 0.25% "
        "from the previous close to the 09:40 candle close, plan a trade in that direction.\n"
        "14:45: buy the at-the-money option on the nearest expiry at the ask, sized to 50% of the capital.\n"
        "15:15: forced exit at the bid. No target or stop. Charges (Kite contract note) give the net P&L.\n"
        "Backtest (NIFTY move, no option costs): 2024-2025 about 0.00% per trade; "
        "2026 +0.034% per trade, 55% right, 123 trades."
    ),
}

COLUMNS = [
    "strategy", "trade_date", "status", "reason", "prediction", "is_expiry_day", "bigday_flagged",
    "prev_close", "price_0945", "morning_move_pct", "range_30m_pct", "threshold_pct", "direction",
    "option_symbol", "option_type", "strike", "expiry", "lot_size", "quantity",
    "entry_time", "entry_spot", "entry_price", "exit_time", "exit_spot", "exit_price",
    "spot_return_pct", "option_return_pct", "pnl",
]
# Added by intraday_analysis_service migration 002; read only when the table has them.
CHARGE_COLUMNS = ["total_charges", "net_pnl", "net_return_pct", "charges_status"]


def load_intraday_rows(start: date | None = None, end: date | None = None,
                       symbol: str = "NIFTY") -> tuple[pd.DataFrame, str]:
    """All IntradayPaperTrade rows in [start, end], newest first. Returns (rows, error)."""
    from technical_analysis_service.common.config import get_settings
    from technical_analysis_service.data_manager.db.client_factory import get_database_client

    settings = get_settings()
    if not settings.supabase_conn_str:
        return pd.DataFrame(columns=COLUMNS + CHARGE_COLUMNS), "SUPABASE_CONN_STR is missing, so intraday trades cannot be loaded."
    try:
        db = get_database_client(settings)
        db.connect()
        try:
            with db.conn.cursor() as cur:
                cur.execute("SELECT to_regclass(%s)", (TABLE,))
                if cur.fetchone()[0] is None:
                    # The intraday service creates the table on its first run.
                    return pd.DataFrame(columns=COLUMNS + CHARGE_COLUMNS), ""
                where, params = ["symbol = %s"], [symbol]
                if start is not None:
                    where.append("trade_date >= %s")
                    params.append(start)
                if end is not None:
                    where.append("trade_date <= %s")
                    params.append(end)
                cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s",
                            (TABLE.strip('"'),))
                present = {r[0] for r in cur.fetchall()}
                charge_cols = [c for c in CHARGE_COLUMNS if c in present]
                select = COLUMNS + charge_cols + [f"NULL AS {c}" for c in CHARGE_COLUMNS if c not in present]
                cur.execute(
                    f"SELECT {', '.join(select)} FROM {TABLE} WHERE {' AND '.join(where)} "
                    "ORDER BY trade_date DESC, strategy",
                    params,
                )
                rows = cur.fetchall()
        finally:
            db.close()
    except Exception as exc:
        return pd.DataFrame(columns=COLUMNS + CHARGE_COLUMNS), f"Could not load intraday paper trades: {exc}"
    return pd.DataFrame(rows, columns=COLUMNS + CHARGE_COLUMNS), ""


def filter_rows(df: pd.DataFrame, strategy: str = "", status: str = "") -> pd.DataFrame:
    out = df
    if strategy:
        out = out[out["strategy"] == strategy]
    if status == "TRADED":
        out = out[out["status"].isin(TRADED_STATUSES)]
    elif status == "SKIPPED":
        out = out[out["status"].astype(str).str.startswith(SKIPPED_PREFIX)]
    elif status == "FAILED":
        out = out[out["status"].isin(("FAILED", "NO_DATA"))]
    elif status:
        out = out[out["status"] == status]
    return out.reset_index(drop=True)


def _num(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce")


def strategy_stats(df: pd.DataFrame) -> dict[str, Any]:
    """Counts and results for one strategy's rows (or all rows)."""
    status = df["status"].astype(str)
    closed = df[status == "CLOSED"]
    spot = _num(closed["spot_return_pct"])
    option = _num(closed["option_return_pct"])
    pnl = _num(closed["pnl"])
    graded = spot.dropna()
    priced = pnl.dropna()
    charged = closed.get("charges_status", pd.Series(index=closed.index, dtype=object)) == "CALCULATED"
    net = _num(closed["net_pnl"])[charged] if "net_pnl" in closed else pd.Series(dtype=float)
    costs = _num(closed["total_charges"])[charged] if "total_charges" in closed else pd.Series(dtype=float)
    skipped = status[status.str.startswith(SKIPPED_PREFIX)]
    return {
        "days": len(df),
        "planned": int(status.isin(("PLANNED", "OPEN", "CLOSED")).sum()),
        "open": int((status == "OPEN").sum()),
        "closed": len(closed),
        "skipped": len(skipped),
        "skip_reasons": skipped.str.removeprefix(SKIPPED_PREFIX).value_counts().to_dict(),
        "failed": int(status.isin(("FAILED", "NO_DATA")).sum()),
        "direction_right_pct": (graded.gt(0).mean() * 100) if len(graded) else None,
        "avg_spot_move_pct": graded.mean() if len(graded) else None,
        "avg_option_return_pct": option.dropna().mean() if option.notna().any() else None,
        "win_rate_pct": (priced.gt(0).mean() * 100) if len(priced) else None,
        "total_pnl": priced.sum() if len(priced) else None,
        "charged": int(charged.sum()),
        "total_charges": costs.sum() if len(costs) else None,
        "total_net_pnl": net.sum() if len(net) else None,
        "net_win_rate_pct": (net.gt(0).mean() * 100) if len(net) else None,
        "first_day": str(df["trade_date"].min()) if len(df) else None,
        "last_day": str(df["trade_date"].max()) if len(df) else None,
    }


def _f(value: Any, fmt: str = ".2f", suffix: str = "") -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "n/a"
    return f"{value:{fmt}}{suffix}"


def build_summary(df: pd.DataFrame) -> str:
    if df.empty:
        return ("No intraday paper-trading rows for these dates yet.\n"
                "The intraday service writes one row per strategy each trading day from 09:46 IST.")
    lines: list[str] = []
    for name, group in sorted(df.groupby("strategy"), key=lambda item: item[0]):
        s = strategy_stats(group)
        skips = ", ".join(f"{reason.lower()} {count}" for reason, count in sorted(s["skip_reasons"].items())) or "none"
        lines += [
            f"{name}  ({s['first_day']} .. {s['last_day']})",
            "=" * 62,
            f"days checked            : {s['days']}",
            f"planned or traded       : {s['planned']}  (open now {s['open']}, closed {s['closed']})",
            f"skipped                 : {s['skipped']}  ({skips})",
            f"failed or no data       : {s['failed']}",
            "",
            f"direction right         : {_f(s['direction_right_pct'], '.1f', '%')} of closed trades",
            f"avg NIFTY move in trade : {_f(s['avg_spot_move_pct'], '+.3f', '%')}",
            f"avg option return       : {_f(s['avg_option_return_pct'], '+.2f', '%')}",
            f"winning trades (gross)  : {_f(s['win_rate_pct'], '.1f', '%')}",
            f"winning trades (net)    : {_f(s['net_win_rate_pct'], '.1f', '%')}",
            f"total gross P&L         : {_f(s['total_pnl'], ',.2f')}",
            f"total charges           : {_f(s['total_charges'], ',.2f')}  ({s['charged']} of {s['closed']} closed trades priced)",
            f"total net P&L           : {_f(s['total_net_pnl'], ',.2f')}",
            "",
        ]
    lines.append("Paper trades only. Gross P&L is the option premium change x quantity. Charges are Kite's "
                 "contract-note charges for the buy and sell (brokerage, STT, exchange and SEBI fees, stamp duty, "
                 "GST); net P&L = gross - charges.")
    return "\n".join(lines)


def build_roster(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for name, group in sorted(df.groupby("strategy"), key=lambda item: item[0]):
        s = strategy_stats(group)
        rows.append({
            "Strategy": name,
            "Days Checked": s["days"],
            "Planned": s["planned"],
            "Open": s["open"],
            "Closed": s["closed"],
            "Skipped": s["skipped"],
            "Failed": s["failed"],
            "Direction Right %": _f(s["direction_right_pct"], ".1f"),
            "Avg NIFTY Move %": _f(s["avg_spot_move_pct"], "+.3f"),
            "Avg Option Return %": _f(s["avg_option_return_pct"], "+.2f"),
            "Win Rate % (Net)": _f(s["net_win_rate_pct"], ".1f"),
            "Gross P&L": _f(s["total_pnl"], ",.2f"),
            "Charges": _f(s["total_charges"], ",.2f"),
            "Net P&L": _f(s["total_net_pnl"], ",.2f"),
        })
    return pd.DataFrame(rows)


def _round(df: pd.DataFrame, columns: dict[str, int]) -> pd.DataFrame:
    out = df.copy()
    for column, digits in columns.items():
        if column in out:
            out[column] = _num(out[column]).round(digits)
    for column in ("entry_time", "exit_time"):
        if column in out:
            out[column] = out[column].map(ist_time)
    return out


def ist_time(value: Any) -> str:
    """A stored timestamp as 'YYYY-MM-DD HH:MM IST'; blank when missing."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return stamp.tz_convert("Asia/Kolkata").strftime("%Y-%m-%d %H:%M IST")


PNL_LABELS = {"pnl": "Gross P&L", "total_charges": "Charges", "net_pnl": "Net P&L",
              "net_return_pct": "Net Return %"}


def _with_charges(df: pd.DataFrame) -> pd.DataFrame:
    """Charges and net P&L only where Kite's charges were calculated; blank otherwise (never assumed 0)."""
    out = df.copy()
    for column in CHARGE_COLUMNS:
        if column not in out:
            out[column] = None
    ok = out["charges_status"] == "CALCULATED"
    for column in ("total_charges", "net_pnl", "net_return_pct"):
        out[column] = _num(out[column]).where(ok)
    return out


def build_daily_table(df: pd.DataFrame) -> pd.DataFrame:
    """One row per strategy and day, including skipped days."""
    out = _round(_with_charges(df), {"morning_move_pct": 3, "range_30m_pct": 3, "spot_return_pct": 3,
                                     "option_return_pct": 2, "pnl": 2, "entry_price": 2, "exit_price": 2,
                                     "total_charges": 2, "net_pnl": 2, "net_return_pct": 2})
    out = out[["trade_date", "strategy", "status", "reason", "prediction", "bigday_flagged",
               "is_expiry_day", "morning_move_pct", "range_30m_pct", "direction", "option_symbol",
               "entry_time", "entry_price", "exit_time", "exit_price",
               "spot_return_pct", "option_return_pct", "pnl", "total_charges", "net_pnl", "net_return_pct"]]
    return out.rename(columns={
        "trade_date": "Trade Date", "strategy": "Strategy", "status": "Status", "reason": "Reason",
        "prediction": "Daily Prediction", "bigday_flagged": "Big Day", "is_expiry_day": "Expiry Day",
        "morning_move_pct": "Morning Move %", "range_30m_pct": "30m Range %", "direction": "Direction",
        "option_symbol": "Option", "entry_time": "Entry Time", "entry_price": "Entry",
        "exit_time": "Exit Time", "exit_price": "Exit", "spot_return_pct": "NIFTY Move %",
        "option_return_pct": "Option Return %", **PNL_LABELS,
    })


def build_trades_table(df: pd.DataFrame, status: str) -> pd.DataFrame:
    """Actual intraday paper trades with the given status (OPEN or CLOSED)."""
    rows = df[df["status"] == status]
    out = _round(_with_charges(rows), {"entry_price": 2, "exit_price": 2, "entry_spot": 2, "exit_spot": 2,
                                       "spot_return_pct": 3, "option_return_pct": 2, "pnl": 2,
                                       "total_charges": 2, "net_pnl": 2, "net_return_pct": 2})
    out = out[["trade_date", "strategy", "direction", "option_symbol", "quantity", "entry_time",
               "entry_spot", "entry_price", "exit_time", "exit_spot", "exit_price",
               "spot_return_pct", "option_return_pct", "pnl", "total_charges", "net_pnl", "net_return_pct"]]
    return out.rename(columns={
        "trade_date": "Trade Date", "strategy": "Strategy", "direction": "Direction",
        "option_symbol": "Option", "quantity": "Qty", "entry_time": "Entry Time",
        "entry_spot": "Entry NIFTY", "entry_price": "Entry", "exit_time": "Exit Time",
        "exit_spot": "Exit NIFTY", "exit_price": "Exit", "spot_return_pct": "NIFTY Move %",
        "option_return_pct": "Option Return %", **PNL_LABELS,
    }).reset_index(drop=True)
