"""Read-only page of one trade date's daily paper trades, linked from the morning email.

    /view/day/YYYY-MM-DD     the trades placed on that date (production, straddle legs, variant)
    /view                    redirects to today's date (IST)

    POST /view/day/YYYY-MM-DD/exit   closes every open trade of that date now, together, at live bids
                                     (exit reason USER_FORCE_EXIT)

It opens without the service API key (see app.py): anyone with the link can read it, and can exit the
day's open paper trades with the Exit button on the day card (after a confirm prompt). It sends X-Robots-Tag: noindex. Every other page and the API still need
TECHNICAL_ANALYSIS_API_KEY.

The day's Net P&L at the top adds up every production trade of the day (both legs of a straddle).
On a day the option-filter variant traded its own contract, the headline is the better of
production and variant, labelled with which one.
Laid out in one portrait column on every screen size: the day's net P&L and status on top, then one
collapsed card per trade (option and its net P&L) that opens to every field, NIFTY at entry and
exit (or now), and a chart of the option's 5-minute quotes with the target and stop as they cascaded.
"""
from __future__ import annotations

import html
import json
import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import re

import pandas as pd
from flask import Response, abort, redirect, request

VIEW_PREFIX = "/view"
DAY_PATH = f"{VIEW_PREFIX}/day"
_EXIT_PATH = re.compile(rf"^{DAY_PATH}/\d{{4}}-\d{{2}}-\d{{2}}/exit$")
PRODUCTION = "Production"
IST = ZoneInfo("Asia/Kolkata")

# (column in prepare_trades_ui_dataframe, label on the page)
FIELDS = [
    ("Status", "Status"), ("Option", "Option"),  # shown on the cards' summary and the day card, not as rows
    ("Direction", "Direction"), ("Prediction Strategy", "Prediction Strategy"), ("Qty", "Qty"), ("Lots", "Lots"),
    ("Entry", "Entry"), ("Entry NIFTY", "Entry NIFTY"), ("Entry Time", "Entry Time"),
    ("Current", "Current"), ("Current NIFTY", "Current NIFTY"),  # open trades only, where Exit goes once closed
    ("Exit", "Exit"), ("Exit NIFTY", "Exit NIFTY"), ("Exit Time", "Exit Time"), ("Exit Reason", "Exit Reason"),
    ("Target", "Target"), ("Stop", "Stop"), ("Gross PnL", "Gross P&L"), ("Charges", "Charges"),
]
MONEY = {"Gross PnL", "Charges"}
COUNTS = {"Qty", "Lots"}
PRICES = {"Entry", "Exit", "Current", "Target", "Stop", "Entry NIFTY", "Current NIFTY", "Exit NIFTY"}
OPEN_ONLY = {"Current", "Current NIFTY"}
# Shown with their move since entry, e.g. 314.65 (+9.81%)
CHANGE_FROM = {"Current": "Entry", "Exit": "Entry", "Current NIFTY": "Entry NIFTY", "Exit NIFTY": "Entry NIFTY"}


def day_url(base_url: str | None, trade_date: date) -> str | None:
    base = (base_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None
    return f"{base}{DAY_PATH}/{trade_date.isoformat()}"


def register_viewer(app) -> None:
    app.add_url_rule(VIEW_PREFIX, "viewer_today", _today, methods=["GET"])
    app.add_url_rule(f"{VIEW_PREFIX}/", "viewer_today_slash", _today, methods=["GET"])
    app.add_url_rule(f"{DAY_PATH}/<day>", "viewer_day", day_view, methods=["GET"])
    app.add_url_rule(f"{DAY_PATH}/<day>/exit", "viewer_exit_day", exit_day, methods=["POST"])


def is_viewer_path(path: str) -> bool:
    return path == VIEW_PREFIX or path.startswith(VIEW_PREFIX + "/")


def is_viewer_exit_path(path: str) -> bool:
    return bool(_EXIT_PATH.match(path))


def exit_day(day: str):
    """The day card's Exit button: close all of the day's open trades now, then back to the page with a notice."""
    try:
        trade_date = date.fromisoformat(day)
    except ValueError:
        abort(404)
    from urllib.parse import urlencode

    from technical_analysis_service.execution.paper import user_force_exit_day

    try:
        result = user_force_exit_day(trade_date)
        closed, failed = result["closed"], result.get("failed", [])
        notice = ("Exited " + ", ".join(f"{c['option']} at {c['exit_price']:,.2f}" for c in closed) + "."
                  if closed else result["reason"])
        if failed:
            notice += " Still open, try again: " + ", ".join(f"{f['option']} ({f['error']})" for f in failed) + "."
    except Exception as exc:
        notice = f"Could not exit, every trade is still open: {exc}"
    return redirect(f"{DAY_PATH}/{trade_date.isoformat()}?{urlencode({'notice': notice[:300]})}", code=303)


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
    if not shown.empty:  # same index as df: keep what the cards need beyond the table columns
        for src, dst in (("signal_id", "_signal_id"), ("entry_underlying_price", "Entry NIFTY")):
            if src in df.columns:
                shown[dst] = df.loc[shown.index, src]
        shown = dashboard.newest_first(shown[shown["Trade Date"].astype(str) == trade_date.isoformat()])
        if "Selection" in shown.columns:  # production first, then the variant
            shown = shown.sort_values("Selection", key=lambda s: s != PRODUCTION, kind="stable").reset_index(drop=True)
    history = load_trade_history(shown["_signal_id"].dropna().astype(int).tolist()) \
        if "_signal_id" in shown.columns else {}
    return _page(trade_date, day_net_pnl(shown), _cards(add_nifty_marks(shown, history), history), error,
                 exit_form=_exit_form(trade_date, shown),
                 notice=request.args.get("notice", "")[:300])


def load_trade_history(signal_ids: list[int]) -> dict[int, dict]:
    """Per trade: its 5-minute quotes (PaperTradeQuote), cascade steps (RATCHET_TARGET events) and
    the first target / stop moves. Never fails the page: on any error, no history."""
    if not signal_ids:
        return {}
    try:
        from technical_analysis_service.common.config import get_settings
        from technical_analysis_service.data_manager.db.client_factory import get_database_client

        db = get_database_client(get_settings())
        db.connect()
        try:
            with db.conn.cursor() as cur:
                cur.execute(
                    'SELECT id, initial_target_move, initial_stop_move FROM "PaperExecutionSignal" WHERE id = ANY(%s)',
                    (signal_ids,),
                )
                history = {int(r[0]): {"target_move": r[1], "stop_move": r[2], "quotes": [], "ratchets": []}
                           for r in cur.fetchall()}
                cur.execute(
                    """SELECT paper_execution_signal_id, event_time, price,
                              (payload_json->'cascade'->>'target_price')::float,
                              (payload_json->'cascade'->>'stop_loss_price')::float
                       FROM "PaperTradeEvent"
                       WHERE paper_execution_signal_id = ANY(%s) AND event_type = 'RATCHET_TARGET'
                       ORDER BY event_time, id""",
                    (signal_ids,),
                )
                for sid, at, price, target, stop in cur.fetchall():
                    history[int(sid)]["ratchets"].append(
                        {"time": at, "price": price, "target": target, "stop": stop})
                cur.execute('SELECT to_regclass(\'"PaperTradeQuote"\')')
                if cur.fetchone()[0] is not None:
                    cur.execute(
                        """SELECT paper_execution_signal_id, quote_time, COALESCE(bid_price, last_price), underlying_price
                           FROM "PaperTradeQuote" WHERE paper_execution_signal_id = ANY(%s)
                           ORDER BY quote_time""",
                        (signal_ids,),
                    )
                    for sid, at, price, nifty in cur.fetchall():
                        history[int(sid)]["quotes"].append({"time": at, "price": price, "nifty": nifty})
        finally:
            db.close()
        return history
    except Exception as exc:  # noqa: BLE001 - the trades still show without their history
        print(f"WARN trade history not loaded: {exc}")
        return {}


def add_nifty_marks(trades: pd.DataFrame, history: dict[int, dict]) -> pd.DataFrame:
    """Current NIFTY (open: the latest quote's) and Exit NIFTY (closed: at the last quote up to the exit)."""
    if trades.empty or "_signal_id" not in trades.columns:
        return trades
    out = trades.copy()
    current, exit_ = [], []
    for _, row in out.iterrows():
        sid = row["_signal_id"]
        quotes = [q for q in history.get(int(sid), {}).get("quotes", []) if q["nifty"] is not None] \
            if pd.notna(sid) else []
        closed = str(row.get("Status", "")).upper() == "CLOSED"
        exit_time = _ts(row.get("Exit Time"))
        if closed and exit_time is not None:
            quotes = [q for q in quotes if _ts(q["time"]) <= exit_time]
        last = quotes[-1]["nifty"] if quotes else None
        current.append(None if closed else last)
        exit_.append(last if closed else None)
    out["Current NIFTY"] = current
    out["Exit NIFTY"] = exit_
    return out


def _ts(value) -> pd.Timestamp | None:
    """A UTC timestamp (naive values are IST, as everywhere in this project), or None."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(ts):
        return None
    return (ts.tz_localize(IST) if ts.tzinfo is None else ts).tz_convert("UTC")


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


def _cards(trades: pd.DataFrame, history: dict[int, dict] | None = None) -> str:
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
            text = "" if (col in OPEN_ONLY and closed) else _fmt(col, row[col])
            if text and col in CHANGE_FROM:
                text += _change(row.get(CHANGE_FROM[col]), row[col])
            if text:
                fields.append(f'<div class="field"><dt>{html.escape(label)}</dt><dd>{text}</dd></div>')
        cards.append(
            '<details class="card"><summary>'
            f'<span class="option">{_fmt("Option", row.get("Option"))}{tag}</span>{net_html}'
            f'</summary><dl>{"".join(fields)}</dl>{_trade_chart(row, history or {})}</details>'
        )
    return "".join(cards)


# Chart geometry (SVG viewBox units); the SVG scales to the card's width.
_W, _H = 440, 220
_LEFT, _RIGHT, _TOP, _BOTTOM = 46, 378, 14, 178
_BUCKET_HOURS = (10, 12, 14)  # 2-hour marks on the time axis, IST
_STOP_EXITS = {"STOP_LOSS_HIT"}
_MAX_QUOTE_GAP = timedelta(minutes=15)  # longer than this between two prices: no line drawn through it


def _trade_chart(row, history: dict[int, dict]) -> str:
    """One line of the option's 5-minute quotes (bid, as the monitor reads it), entry to exit or now,
    with the target and stop as stepped dashed lines: each target hit moves both up (cascade)."""
    sid = row.get("_signal_id")
    trade = history.get(int(sid)) if sid is not None and pd.notna(sid) else None
    entry_time, entry = _ts(row.get("Entry Time")), _num(row.get("Entry"))
    if not trade or entry_time is None or entry is None:
        return ""
    closed = str(row.get("Status", "")).upper() == "CLOSED"
    exit_time, exit_price = _ts(row.get("Exit Time")), _num(row.get("Exit"))
    end = exit_time if closed and exit_time is not None else None
    quotes = [(_ts(q["time"]), float(q["price"]), _num(q.get("nifty"))) for q in trade["quotes"]
              if q["price"] is not None]
    quotes = [(t, p, n) for t, p, n in quotes if t > entry_time and (end is None or t <= end)]
    if len(quotes) < 2:
        return ('<p class="chart-empty">No 5-minute price history for this trade '
                '(kept from 31 Dec 2026 onwards).</p>')
    # (time, price, NIFTY, what the point is) for the line and its hover readout
    marks = [(entry_time, entry, _num(row.get("Entry NIFTY")), "Entry")] + [(t, p, n, "") for t, p, n in quotes]
    # A target hit is a real price at its time (the bid that hit it): on the line even without a quote there.
    seen = {t for t, *_ in marks}
    for r in trade["ratchets"]:
        at, price = _ts(r["time"]), _num(r["price"])
        if at is not None and price is not None and at > entry_time and at not in seen \
                and (not closed or exit_time is None or at <= exit_time):
            marks.append((at, price, None, ""))
            seen.add(at)
    marks.sort(key=lambda m: m[0])
    if closed and exit_time is not None and exit_price is not None and exit_time >= marks[-1][0]:
        marks.append((exit_time, exit_price, _num(row.get("Exit NIFTY")), "Exit"))
    points = [(t, p) for t, p, _, _ in marks]
    end = points[-1][0]

    # Target / stop over time: the first levels at entry, then each cascade step.
    steps = []
    target_move, stop_move = _num(trade.get("target_move")), _num(trade.get("stop_move"))
    if target_move is not None and stop_move is not None:
        steps.append((entry_time, entry + target_move, max(0.0, entry - stop_move)))
    hits = []
    for r in trade["ratchets"]:
        at = _ts(r["time"])
        if at is None or at < entry_time or at > end:
            continue
        hits.append((at, _num(r["price"])))
        if r["target"] is not None and r["stop"] is not None:
            steps.append((at, float(r["target"]), float(r["stop"])))

    values = [p for _, p in points] + [v for _, t, s in steps for v in (t, s)]
    lo, hi = min(values), max(values)
    pad = (hi - lo) * 0.06 or max(hi * 0.02, 1.0)
    ticks = _nice_ticks(lo - pad, hi + pad)
    y_lo, y_hi = min(ticks[0], lo - pad), max(ticks[-1], hi + pad)
    t0, span = entry_time, max((end - entry_time).total_seconds(), 60.0)

    def x(t):
        return _LEFT + (t - t0).total_seconds() / span * (_RIGHT - _LEFT)

    def y(v):
        return _BOTTOM - (v - y_lo) / (y_hi - y_lo) * (_BOTTOM - _TOP)

    out = [f'<svg class="chart" viewBox="0 0 {_W} {_H}" role="img" '
           f'aria-label="Option price from entry to {"exit" if closed else "now"}, with target and stop">']
    for v in ticks:  # 3-4 price gridlines
        if y_lo <= v <= y_hi:
            out.append(f'<line class="grid" x1="{_LEFT}" x2="{_RIGHT}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                       f'<text class="axis" x="{_LEFT - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{_short(v)}</text>')
    for cls, idx in (("target", 1), ("stop", 2)):
        if steps:
            path = f"M{x(steps[0][0]):.1f},{y(steps[0][idx]):.1f}"
            for at, *levels in steps[1:]:
                path += f"H{x(at):.1f}V{y(levels[idx - 1]):.1f}"
            path += f"H{_RIGHT}"
            out.append(f'<path class="{cls}" d="{path}"/>')
            name = "T" if cls == "target" else "SL"
            for n, step in enumerate(steps, 1):  # every level: T1/SL1 at entry, then one pair per target hit
                text = f"{name}{n} {_short(step[idx])}"
                if n == len(steps):  # the level in force now, at the right edge
                    out.append(f'<text class="lvl {cls}-text" x="{_RIGHT + 4}" y="{y(step[idx]) + 4:.1f}">{text}</text>')
                else:  # an earlier level, at the start of its segment: target above its line, stop below
                    dy = -4 if cls == "target" else 12
                    out.append(f'<text class="lvl {cls}-text" x="{x(step[0]) + 3:.1f}" '
                               f'y="{y(step[idx]) + dy:.1f}">{text}</text>')
    # The price line is solid only where quotes are 5 minutes apart; across a gap (no snapshots kept,
    # e.g. before the quote log started) a faint dotted line, never a made-up path.
    runs = [[points[0]]]
    for prev, cur in zip(points, points[1:]):
        if (cur[0] - prev[0]) > _MAX_QUOTE_GAP:
            gx1, gx2, gy1, gy2 = x(prev[0]), x(cur[0]), y(prev[1]), y(cur[1])
            out.append(f'<line class="gap" x1="{gx1:.1f}" y1="{gy1:.1f}" x2="{gx2:.1f}" y2="{gy2:.1f}"/>')
            if gx2 - gx1 > 90:
                out.append(f'<text class="gap-text" x="{(gx1 + gx2) / 2:.1f}" y="{_BOTTOM - 6}" '
                           f'text-anchor="middle">no snapshots</text>')
            runs.append([cur])
        else:
            runs[-1].append(cur)
    for run in runs:
        if len(run) == 1:  # a lone price between two gaps
            out.append(f'<circle class="dot-entry" cx="{x(run[0][0]):.1f}" cy="{y(run[0][1]):.1f}" r="2.5"/>')
        else:
            line = " ".join(f"{x(t):.1f},{y(p):.1f}" for t, p in run)
            out.append(f'<polyline class="price" points="{line}"/>')
    out.append(f'<circle class="dot-entry" cx="{x(entry_time):.1f}" cy="{y(entry):.1f}" r="3.5"/>')
    for n, (at, price) in enumerate(hits, 1):
        if price is None:
            continue
        out.append(f'<circle class="dot-hit" cx="{x(at):.1f}" cy="{y(price):.1f}" r="4.5"/>')
    if closed:
        reason = str(row.get("Exit Reason") or "")
        cls = "dot-stop" if reason in _STOP_EXITS else "dot-hit" if reason == "TARGET_HIT" else "dot-exit"
        out.append(f'<circle class="{cls}" cx="{x(points[-1][0]):.1f}" cy="{y(points[-1][1]):.1f}" r="4.5"/>')
        if reason in _STOP_EXITS:
            out.append(f'<text class="stop-text" x="{x(points[-1][0]) - 6:.1f}" y="{y(points[-1][1]) + 16:.1f}" '
                       f'text-anchor="end">SL hit</text>')

    # Time axis: entry and exit (or now) times, and the 2-hour marks between them.
    axis_y = _BOTTOM + 16
    out.append(f'<line class="base" x1="{_LEFT}" x2="{_RIGHT}" y1="{_BOTTOM}" y2="{_BOTTOM}"/>')
    labels = [(_LEFT, _hhmm(entry_time), "start", "edge"), (_RIGHT, _hhmm(end), "end", "edge")]
    day = entry_time.tz_convert(IST).normalize()
    for hour in _BUCKET_HOURS:
        mark = (day + timedelta(hours=hour)).tz_convert("UTC")
        if entry_time < mark < end and _LEFT + 40 < x(mark) < _RIGHT - 40:
            labels.append((x(mark), f"{hour:02d}:00", "middle", "bucket"))
    for px, text, anchor, cls in labels:
        out.append(f'<line class="tick" x1="{px:.1f}" x2="{px:.1f}" y1="{_BOTTOM}" y2="{_BOTTOM + 4}"/>'
                   f'<text class="axis {cls}" x="{px:.1f}" y="{axis_y}" text-anchor="{anchor}">{text}</text>')
    out.append(f'<text class="axis" x="{_LEFT}" y="{axis_y + 16}">Entry</text>'
               f'<text class="axis" x="{_RIGHT}" y="{axis_y + 16}" text-anchor="end">'
               f'{"Exit" if closed else "Latest"}</text>')
    out.append(f'<g class="hover" visibility="hidden"><line x1="0" x2="0" y1="{_TOP}" y2="{_BOTTOM}"/>'
               '<circle r="4.5" cx="0" cy="0"/></g>')
    out.append("</svg>")
    hit_names = {at: f"T{n} hit" for n, (at, _) in enumerate(hits, 1)}
    readout = []
    for t, p, n, what in marks:
        label = what or hit_names.get(t, "")
        if closed and t == end and str(row.get("Exit Reason") or "") in _STOP_EXITS:
            label = "SL hit"
        level = ""
        if steps:  # the levels in force at that point (at a hit: the ones it hit)
            k = max(i for i, step in enumerate(steps) if i == 0 or step[0] < t)
            level = f"T{k + 1} {steps[k][1]:,.2f} \u00b7 SL{k + 1} {steps[k][2]:,.2f}"
        readout.append([round(x(t), 1), round(y(p), 1), _hhmm(t), f"{p:,.2f}",
                        f"{n:,.2f}" if n is not None else "", label, level])
    data = html.escape(json.dumps(readout, separators=(",", ":")), quote=True)
    return (f'<div class="chart-wrap" data-pts="{data}">{"".join(out)}'
            '<div class="tip" hidden></div></div>')


def _nice_ticks(lo: float, hi: float, count: int = 4) -> list[float]:
    """3-4 round price levels covering lo..hi."""
    raw = (hi - lo) / (count - 1) if hi > lo else 1.0
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    first = math.floor(lo / step) * step
    ticks = [first + i * step for i in range(count + 1)]
    while len(ticks) > 3 and ticks[-2] >= hi:
        ticks.pop()
    return ticks


def _num(value) -> float | None:
    num = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    return float(num) if pd.notna(num) else None


def _short(value: float) -> str:
    return f"{value:,.0f}" if abs(value) >= 100 else f"{value:,.1f}"


def _hhmm(ts: pd.Timestamp) -> str:
    return ts.tz_convert(IST).strftime("%H:%M")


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


def _change(base, value) -> str:
    """ (+1.23%) in green or (-1.23%) in red: the move from base to value; empty when either is missing."""
    base, value = _num(base), _num(value)
    if base is None or value is None or base == 0:
        return ""
    pct = (value - base) / base * 100
    tone = "pos" if pct > 0 else "neg" if pct < 0 else ""
    return f' <span class="chg {tone}">({pct:+.2f}%)</span>'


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


def _exit_form(trade_date: date, trades: pd.DataFrame) -> str:
    """One Exit button for the whole day, while any trade is open: every open trade goes together."""
    if trades.empty or "Status" not in trades.columns:
        return ""
    open_ = trades[trades["Status"].astype(str).str.upper() != "CLOSED"]
    if open_.empty:
        return ""
    n = len(open_)
    what = "the open trade" if n == 1 else f"all {n} open trades"
    prompt = html.escape(json.dumps(f"Exit {what} now at the live bid?"))
    return (f'<form class="exit" method="post" action="{DAY_PATH}/{trade_date.isoformat()}/exit" '
            f'onsubmit="return confirm({prompt})"><button type="submit">Exit day</button></form>')


def _page(trade_date: date, day: dict | None, body: str, error: str = "", notice: str = "",
          exit_form: str = "") -> Response:
    err = f'<p class="error">{html.escape(error)}</p>' if error else ""
    err += f'<p class="notice">{html.escape(notice)}</p>' if notice else ""
    page = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Stockie | trades {trade_date.isoformat()}</title>
<style>{STYLE}</style>
</head><body><main>
<h1>Paper trades <span class="date">{trade_date.strftime("%a %d %b %Y")}</span></h1>
{err}{_headline(day)}{exit_form}{body}
<p class="foot">Paper trades only. Times in IST.</p>
</main><script>{SCRIPT}</script></body></html>"""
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
.notice{background:#eef4ff;border:1px solid #c7d7fe;color:#3538cd;border-radius:10px;padding:10px 12px;font-size:14px}
.exit{margin:0 0 14px}
.exit button{width:100%;padding:11px;border:1px solid var(--neg);background:#fff;color:var(--neg);border-radius:10px;
font:inherit;font-weight:600;cursor:pointer}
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
.chg{font-size:13px;font-weight:600;white-space:nowrap}
.chart-wrap{border-top:1px solid var(--line);padding:10px 0 12px;position:relative;touch-action:pan-y}
.chart .hover line{stroke:#98a2b3;stroke-width:1;stroke-dasharray:2 3}
.chart .hover circle{fill:#2563eb;stroke:#fff;stroke-width:2}
.tip{position:absolute;top:2px;transform:translateX(-50%);background:#1f2937;color:#fff;border-radius:8px;
padding:5px 9px;font-size:12px;line-height:1.35;white-space:nowrap;pointer-events:none;z-index:2}
.tip b{font-weight:600}.tip span{color:#cbd5e1}
.chart{width:100%;height:auto;display:block}
.chart text{font-size:11px;fill:var(--muted)}
.chart .grid{stroke:var(--line);stroke-width:1}
.chart .base,.chart .tick{stroke:#98a2b3;stroke-width:1}
.chart .price{fill:none;stroke:#2563eb;stroke-width:2;stroke-linejoin:round}
.chart .target,.chart .stop{fill:none;stroke-width:1.5;stroke-dasharray:5 4}
.chart .target{stroke:var(--pos)}.chart .stop{stroke:var(--neg)}
.chart .target-text,.chart .hit-text{fill:var(--pos);font-weight:600}
.chart .lvl{font-size:10.5px}
.chart .stop-text{fill:var(--neg);font-weight:600}
.chart .dot-entry{fill:#2563eb}
.chart .gap{stroke:#98a2b3;stroke-width:1.5;stroke-dasharray:1 4;stroke-linecap:round}
.chart .gap-text{font-size:10px;fill:#98a2b3}
.chart .dot-hit{fill:var(--pos);stroke:#fff;stroke-width:1.5}
.chart .dot-stop{fill:var(--neg);stroke:#fff;stroke-width:1.5}
.chart .dot-exit{fill:#475467;stroke:#fff;stroke-width:1.5}
.chart-empty{color:var(--muted);font-size:13px;border-top:1px solid var(--line);margin:0;padding:10px 0 12px}
"""

# Hover / touch on a chart: the nearest 5-minute quote's time, option price and NIFTY.
SCRIPT = """
document.querySelectorAll('.chart-wrap[data-pts]').forEach(function (wrap) {
  var pts = JSON.parse(wrap.dataset.pts), svg = wrap.querySelector('svg'), tip = wrap.querySelector('.tip');
  var g = svg.querySelector('.hover'), line = g.querySelector('line'), dot = g.querySelector('circle');
  function show(ev) {
    var box = svg.getBoundingClientRect(), vx = (ev.clientX - box.left) * %d / box.width, best = pts[0];
    pts.forEach(function (p) { if (Math.abs(p[0] - vx) < Math.abs(best[0] - vx)) best = p; });
    line.setAttribute('x1', best[0]); line.setAttribute('x2', best[0]);
    dot.setAttribute('cx', best[0]); dot.setAttribute('cy', best[1]);
    g.setAttribute('visibility', 'visible');
    tip.innerHTML = '<b>' + best[2] + (best[5] ? ' \u00b7 ' + best[5] : '') + '</b><br>Option \u20b9' + best[3]
      + (best[4] ? '<br><span>NIFTY ' + best[4] + '</span>' : '')
      + (best[6] ? '<br><span>' + best[6] + '</span>' : '');
    tip.hidden = false;
    var px = box.left - wrap.getBoundingClientRect().left + best[0] / %d * box.width, half = tip.offsetWidth / 2;
    tip.style.left = Math.min(Math.max(px, half), wrap.clientWidth - half) + 'px';
  }
  function hide() { g.setAttribute('visibility', 'hidden'); tip.hidden = true; }
  svg.addEventListener('pointermove', show);
  svg.addEventListener('pointerdown', show);
  svg.addEventListener('pointerleave', function (ev) { if (ev.pointerType === 'mouse') hide(); });
});
""" % (_W, _W)
