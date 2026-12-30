"""Read-only page of one trade date's daily paper trades, linked from the morning email.

    /view/day/YYYY-MM-DD     the trades placed on that date (production, straddle legs, variant)
    /view                    redirects to today's date (IST)

It opens without the service API key (see app.py): anyone with the link can read it. It has no
forms and no actions, and sends X-Robots-Tag: noindex. Every other page and the API still need
TECHNICAL_ANALYSIS_API_KEY.

The day's Net P&L at the top adds up every production trade of the day (both legs of a straddle).
On a day the option-filter variant traded its own contract, the headline is the better of
production and variant, labelled with which one.
Laid out in one portrait column on every screen size: the day's net P&L and status on top, then one
collapsed card per trade (option and its net P&L) that opens to every field.
"""
from __future__ import annotations

import html
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
from flask import Response, abort, redirect

VIEW_PREFIX = "/view"
DAY_PATH = f"{VIEW_PREFIX}/day"
PRODUCTION = "Production"

# (column in prepare_trades_ui_dataframe, label on the page)
FIELDS = [
    ("Status", "Status"), ("Option", "Option"),  # shown on the cards' summary and the day card, not as rows
    ("Direction", "Direction"), ("Prediction Strategy", "Prediction Strategy"), ("Qty", "Qty"), ("Lots", "Lots"),
    ("Entry", "Entry"), ("Entry Time", "Entry Time"),
    ("Current", "Current"),  # open trades only, in the place Exit takes once closed
    ("Exit", "Exit"), ("Exit Time", "Exit Time"), ("Exit Reason", "Exit Reason"),
    ("Target", "Target"), ("Stop", "Stop"), ("Gross PnL", "Gross P&L"), ("Charges", "Charges"),
]
MONEY = {"Gross PnL", "Charges"}
COUNTS = {"Qty", "Lots"}
PRICES = {"Entry", "Exit", "Current", "Target", "Stop"}


def day_url(base_url: str | None, trade_date: date) -> str | None:
    base = (base_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None
    return f"{base}{DAY_PATH}/{trade_date.isoformat()}"


def register_viewer(app) -> None:
    app.add_url_rule(VIEW_PREFIX, "viewer_today", _today, methods=["GET"])
    app.add_url_rule(f"{VIEW_PREFIX}/", "viewer_today_slash", _today, methods=["GET"])
    app.add_url_rule(f"{DAY_PATH}/<day>", "viewer_day", day_view, methods=["GET"])


def is_viewer_path(path: str) -> bool:
    return path == VIEW_PREFIX or path.startswith(VIEW_PREFIX + "/")


def _today():
    return redirect(f"{DAY_PATH}/{datetime.now(ZoneInfo('Asia/Kolkata')).date().isoformat()}")


def day_view(day: str) -> Response:
    try:
        trade_date = date.fromisoformat(day)
    except ValueError:
        abort(404)
    from technical_analysis_service import dashboard

    df, error = dashboard.load_live_executed_trades()
    shown = dashboard.prepare_trades_ui_dataframe(df) if not df.empty else pd.DataFrame()
    if not shown.empty:
        shown = dashboard.newest_first(shown[shown["Trade Date"].astype(str) == trade_date.isoformat()])
        if "Selection" in shown.columns:  # production first, then the variant
            shown = shown.sort_values("Selection", key=lambda s: s != PRODUCTION, kind="stable").reset_index(drop=True)
    return _page(trade_date, day_net_pnl(shown), _cards(shown), error)


def day_net_pnl(trades: pd.DataFrame) -> dict | None:
    """The day's headline net P&L: production's (all legs), or the variant's when it traded and did better."""
    if trades.empty or "Net PnL" not in trades.columns:
        return None
    net = pd.to_numeric(trades["Net PnL"], errors="coerce")
    selection = trades["Selection"] if "Selection" in trades.columns else pd.Series(PRODUCTION, index=trades.index)
    is_prod = selection == PRODUCTION
    production = float(net[is_prod].sum()) if is_prod.any() else None
    variant = float(net[~is_prod].sum()) if (~is_prod).any() else None
    open_ = bool((trades["Status"] == "OPEN").any()) if "Status" in trades.columns else False
    if variant is not None and (production is None or variant > production):
        headline, source = variant, "variant"
    else:
        headline, source = production, "production"
    return {"headline": headline, "source": source if variant is not None else "",
            "status": "Open" if open_ else "Closed", "open": open_}


def _cards(trades: pd.DataFrame) -> str:
    """One collapsible card per trade: collapsed it shows the option and its net P&L; open, every field."""
    if trades.empty:
        return '<p class="empty">No paper trades on this date.</p>'
    cards = []
    for _, row in trades.iterrows():
        closed = str(row.get("Status", "")).upper() == "CLOSED"
        tag = "" if row.get("Selection", PRODUCTION) == PRODUCTION else '<span class="tag">Variant</span>'
        net = pd.to_numeric(pd.Series([row.get("Net PnL")]), errors="coerce").iloc[0]
        net_html = (f'<span class="trade-net {"pos" if net > 0 else "neg" if net < 0 else ""}">{_money(net)}</span>'
                    if pd.notna(net) else "")
        fields = []
        for col, label in FIELDS:
            if col in ("Option", "Status") or col not in trades.columns:
                continue
            text = "" if (col == "Current" and closed) else _fmt(col, row[col])
            if text:
                fields.append(f'<div class="field"><dt>{html.escape(label)}</dt><dd>{text}</dd></div>')
        cards.append(
            '<details class="card"><summary>'
            f'<span class="option">{_fmt("Option", row.get("Option"))}{tag}</span>{net_html}'
            f'</summary><dl>{"".join(fields)}</dl></details>'
        )
    return "".join(cards)


def _fmt(col: str, value) -> str:
    from technical_analysis_service.dashboard import _is_time_column, _to_ist_text

    if value is None or (isinstance(value, float) and pd.isna(value)) or value is pd.NaT:
        return ""
    if _is_time_column(col):
        return html.escape(str(_to_ist_text(pd.Series([value])).iloc[0]))
    num = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if col in MONEY and pd.notna(num):
        return _money(num)
    if col in COUNTS and pd.notna(num):
        return f"{num:,.0f}"
    if col in PRICES and pd.notna(num):
        return f"{num:,.2f}"
    return html.escape(str(value))


def _money(value: float) -> str:
    return f"{'-' if value < 0 else ''}&#8377;{abs(value):,.0f}"


def _headline(day: dict | None) -> str:
    if not day or day["headline"] is None:
        return ""
    value = day["headline"]
    tone = "pos" if value > 0 else "neg" if value < 0 else ""
    label = "Net P&amp;L" + (" so far" if day["open"] else "")
    source = f' <small>({day["source"]})</small>' if day["source"] else ""
    status = f'<span class="status {day["status"].lower()}">{day["status"]}</span>'
    return (f'<div class="net"><div class="net-head"><span>{label}</span>{status}</div>'
            f'<b class="{tone}">{_money(value)}</b>{source}</div>')


def _page(trade_date: date, day: dict | None, body: str, error: str = "") -> Response:
    err = f'<p class="error">{html.escape(error)}</p>' if error else ""
    page = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Stockie | trades {trade_date.isoformat()}</title>
<style>{STYLE}</style>
</head><body><main>
<h1>Paper trades <span class="date">{trade_date.strftime("%a %d %b %Y")}</span></h1>
{err}{_headline(day)}{body}
<p class="foot">Paper trades only. Times in IST.</p>
</main></body></html>"""
    response = Response(page, mimetype="text/html")
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Cache-Control"] = "no-store"
    return response


STYLE = """
:root{--bg:#f6f8fb;--panel:#fff;--text:#1f2937;--muted:#667085;--line:#e4e7ec;--pos:#047857;--neg:#b42318}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--text);font-size:15px}
main{max-width:480px;margin:0 auto;padding:16px}
h1{font-size:18px;margin:4px 0 14px;display:flex;justify-content:space-between;align-items:baseline;gap:12px}
h1 .date{color:var(--muted);font-weight:500;font-size:15px;text-align:right}
.net{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:14px}
.net span{display:block;color:var(--muted);font-size:13px}
.net b{font-size:30px}
.net small{color:var(--muted);font-size:14px}
.pos{color:var(--pos)}.neg{color:var(--neg)}
.empty,.foot{color:var(--muted)}
.foot{font-size:12px;margin-top:20px;text-align:center}
.error{background:#fef3f2;color:var(--neg);border:1px solid #fecdca;border-radius:8px;padding:10px}
.net-head{display:flex;justify-content:space-between;align-items:center}
.tag,.status{border-radius:999px;padding:3px 10px;font-size:12px;font-weight:600}
.tag{background:#eef4ff;color:#3538cd;margin-left:8px;vertical-align:middle}
.status.closed{background:#f2f4f7;color:#344054}
.status.open{background:#ecfdf3;color:var(--pos)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:0 14px;margin-bottom:10px}
summary{list-style:none;display:flex;justify-content:space-between;align-items:center;gap:10px;padding:14px 0;cursor:pointer}
summary::-webkit-details-marker{display:none}
summary::after{content:"\\25BE";color:var(--muted);font-size:14px;transition:transform .15s}
details[open] summary::after{transform:rotate(180deg)}
details[open] summary{border-bottom:1px solid var(--line)}
.option{font-weight:700;font-size:15px;word-break:break-all;flex:1}
.trade-net{font-weight:700;font-size:15px;white-space:nowrap}
dl{margin:0;padding-bottom:6px}
.field{display:flex;justify-content:space-between;gap:12px;padding:8px 0;border-bottom:1px dashed var(--line)}
.field:last-child{border-bottom:0}
dt{color:var(--muted)}
dd{margin:0;text-align:right;font-weight:500}
"""
