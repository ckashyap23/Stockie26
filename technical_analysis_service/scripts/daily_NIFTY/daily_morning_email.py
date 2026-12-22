"""Morning email: trade date, NIFTY prediction and overall news score in the subject; option and paper-trade details in the body;
the news service's article-level scores (every article, its Gemini score and its seed) attached as a CSV.

Runs as the `morning-email` job (09:32 IST, after prediction at 09:24 and paper entry at 09:27). It never fails the morning on missing
pieces: a missing news score, paper trade or attachment is reported inside the email instead.

    python -m technical_analysis_service.scripts.daily_NIFTY.daily_morning_email [--trade-date YYYY-MM-DD] [--dry-run]

Environment: EMAIL_PROVIDER, RESEND_API_KEY, EMAIL_FROM, NOTIFY_EMAIL_TO (see common/mailer.py); NEWS_SERVICE_URL and NEWS_API_KEY
(the news service's base URL and one of its API_KEYS) for the attachment. On Railway use the private address, for example
http://<news-service-name>.railway.internal:8080.
"""
from __future__ import annotations

from technical_analysis_service.runtime import load_environment

import argparse
import html
import os
import sys
from datetime import date

import requests

load_environment()

from technical_analysis_service.common import mailer
from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.client_factory import get_database_client
from technical_analysis_service.scripts.Common.schedule_guard import skip_if_weekend
from technical_analysis_service.scripts.daily_NIFTY.daily_signal_summary import _default_trade_date, fetch_signal_summary

TRADE_DIRECTIONS = {"CALL", "PUT"}


def _num(value, digits: int = 2) -> str:
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return "-"


def _signed(value) -> str:
    try:
        return f"{float(value):+.2f}"
    except (TypeError, ValueError):
        return "n/a"


def _pct(value) -> str:
    try:
        return f"{float(value) * 100:.2f}% NIFTY move"
    except (TypeError, ValueError):
        return "-"


def _is_straddle_leg(trade: dict) -> bool:
    return (trade.get("strategy_leg") or "SINGLE").upper() != "SINGLE"


def _status(trade: dict) -> str:
    return (trade.get("trade_status") or trade.get("signal_status") or "-").upper()


def bigday_lines(direction: str, flag: dict | None, legs: list[dict]) -> list[str]:
    """The big-day flag and, on a NO_POSITION day with the flag set, the straddle's two legs."""
    lines = ["", "Big-day flag (09:20 read: will NIFTY move 0.6% from the open either way?)"]
    if not flag:
        return lines + ["  Not scored for this date (the prediction job records it; check its log)."]
    if (flag.get("status") or "").upper() != "SCORED":
        missing = flag.get("missing_inputs") or "-"
        return lines + [f"  Not scored: missing inputs ({missing}). No straddle."]
    state = "ON" if flag.get("flagged") else "off"
    lines.append(f"  {state}: score {_num(flag.get('score'), 3)} vs threshold {_num(flag.get('threshold'), 3)}")
    if not flag.get("flagged"):
        return lines
    if not legs:
        return lines + ["  Straddle: none found yet (paper entry may have failed or still be pending)."]
    lines += ["", "Big-day straddle (buy the at-the-money CALL and PUT; both exit at 15:10, no target or stop)"]
    total = 0.0
    for leg in sorted(legs, key=lambda t: t.get("strategy_leg") or ""):
        price = leg.get("entry_price") or leg.get("planned_entry_price")
        try:
            quantity, lot_size = int(leg.get("quantity")), int(leg.get("lot_size"))
            size = f"{quantity // lot_size} lots x {lot_size} = {quantity} units"
            amount = float(quantity) * float(price)
            total += amount if _status(leg) != "FAILED" else 0.0
            amount_text = f"Rs {amount:,.2f}"
        except (TypeError, ValueError, ZeroDivisionError):
            size, amount_text = "-", "-"
        lines.append(f"  {leg.get('strategy_leg')} [{_status(leg)}]  {leg.get('option_symbol') or '-'}  "
                     f"{size}  entry {_num(price)}  amount {amount_text}")
    if any(_status(leg) == "FAILED" for leg in legs):
        lines.append("  Entry failed: neither leg was bought.")
    else:
        lines.append(f"  Total premium: Rs {total:,.2f}")
    return lines


def variant_lines(summary: dict, variant: dict | None) -> list[str]:
    """One line on the option-filter variant (paper-only comparison, its own model_version)."""
    from technical_analysis_service.analysis.optionselection.variants import MIN_PREV_SESSION_VOLUME

    head = f"Option filter test (previous-day volume >= {MIN_PREV_SESSION_VOLUME:,}): "
    if not variant or not variant.get("selection"):
        return ["", head + "not run for this date."]
    selection = variant["selection"]
    symbol = selection.get("primary_buy_symbol")
    if not symbol:
        return ["", head + f"no trade ({selection.get('no_trade_reason') or 'no candidate'})."]
    if symbol == summary.get("option_instrument"):
        return ["", head + "same contract as above, no separate trade."]
    trades = variant.get("trades") or []
    if not trades:
        return ["", head + f"picked {symbol}; paper trade not found yet."]
    trade = trades[0]
    price = trade.get("entry_price") or trade.get("planned_entry_price")
    return ["", head + f"picked {symbol} [{_status(trade)}] entry {_num(price)}."]


def build_message(
    trade_date: date,
    symbol: str,
    summary: dict,
    trades: list[dict],
    attachment_note: str,
    bigday: dict | None = None,
    variant: dict | None = None,
) -> tuple[str, str, str]:
    """Return (subject, plain text, html). Pure function: all data comes in as arguments."""
    direction = (summary.get("direction") or "").upper() if summary else ""
    legs = [t for t in trades if _is_straddle_leg(t)]
    trades = [t for t in trades if not _is_straddle_leg(t)]
    if not summary:
        label = "NO PREDICTION"
    elif direction in TRADE_DIRECTIONS:
        label = direction
    elif any(_status(leg) != "FAILED" for leg in legs):
        label = "STRADDLE"
    else:
        label = "NO TRADE"
    news = summary.get("news_score") if summary else None
    news_text = _signed(news) + (f" ({summary['news_direction']})" if summary and news is not None and summary.get("news_direction") else "")
    subject = f"Stockie {trade_date.isoformat()} | {symbol} {label} | News {_signed(news)}"

    lines = [f"{symbol}  trade date {trade_date.isoformat()}"]
    if not summary:
        lines += ["", "No prediction row exists for this trade date yet. Check the prediction job."]
    else:
        lines.append(f"Signal date: {summary.get('signal_date') or '-'}")
        lines.append(f"Prediction: {label}" + (f"  (strategy: {summary['selected_strategy']})" if summary.get("selected_strategy") else ""))
        confidence = summary.get("news_confidence")
        lines.append(f"News score: {news_text}" + (f", confidence {_num(confidence)}" if confidence is not None else ""))
        if news is None:
            lines.append("  (the 08:30 news run has not published a score for this date)")
        lines.append(f"Signal strength: {_num(summary.get('strength_score'))}")
        if direction in TRADE_DIRECTIONS:
            lines += [
                "",
                "Selected option",
                f"  Instrument: {summary.get('option_instrument') or '-'}",
                f"  Type / strike / expiry: {summary.get('option_type') or '-'} / {summary.get('strike') or '-'} / {summary.get('expiry') or '-'}",
                f"  Reference entry price: {_num(summary.get('entry_ref_price'))}",
            ]
            if not summary.get("option_instrument") and summary.get("no_trade_reason"):
                lines.append(f"  Option selection found no trade: {summary['no_trade_reason']}")
            if not trades:
                lines += ["", "Paper trade: none found yet (paper entry may have failed or still be pending)."]
            for trade in trades:
                unit_price = trade.get("entry_price") or trade.get("planned_entry_price")
                quantity = trade.get("quantity")
                lot_size = trade.get("lot_size")
                try:
                    lots = f"{int(quantity) // int(lot_size)} lots x {int(lot_size)} = {int(quantity)} units"
                    amount = f"Rs {float(quantity) * float(unit_price):,.2f}"
                except (TypeError, ValueError, ZeroDivisionError):
                    lots, amount = "-", "-"
                lines += [
                    "",
                    f"Paper trade [{trade.get('trade_status') or trade.get('signal_status') or '-'}]  {trade.get('option_symbol') or ''}",
                    f"  Size: {lots}",
                    f"  Entry price: {_num(unit_price)}    Amount (premium): {amount}",
                    f"  Target: {_num(trade.get('target_1_price'))}  ({_pct(trade.get('target_1_pct'))})",
                    f"  Stop loss: {_num(trade.get('stop_loss_price'))}  ({_pct(trade.get('stop_loss_pct'))})",
                ]
            lines += variant_lines(summary, variant)
        else:
            reason = summary.get("no_trade_reason")
            lines += ["", "No directional option trade for this date." + (f" Reason: {reason}" if reason else "")]
            # The big-day straddle only trades NO_POSITION days, so the section is left out on CALL / PUT days.
            lines += bigday_lines(direction, bigday, legs)
    lines += ["", attachment_note]
    text = "\n".join(lines)
    page = f'<pre style="font-family:Consolas,Menlo,monospace;font-size:13px;line-height:1.5">{html.escape(text)}</pre>'
    return subject, text, page


def fetch_variant(db, trade_date: date, symbol: str, model_version: str) -> dict | None:
    """The option-filter variant's selection and paper trade for trade_date; None on any error."""
    from technical_analysis_service.analysis.optionselection.variants import variant_model_version

    variant_version = variant_model_version(model_version)
    try:
        with db.conn.cursor() as cur:
            cur.execute(
                """SELECT primary_buy_symbol, no_trade_reason FROM "NiftyOptionSelection"
                   WHERE UPPER(symbol) = %s AND model_version = %s AND next_trade_date = %s""",
                (symbol.upper(), variant_version, trade_date),
            )
            row = cur.fetchone()
        if row is None:
            return None
        selection = {"primary_buy_symbol": row[0], "no_trade_reason": row[1]}
        return {"selection": selection, "trades": fetch_trades(db, trade_date, symbol, variant_version)}
    except Exception:  # noqa: BLE001 - the comparison line is optional
        db.conn.rollback()
        return None


def fetch_trades(db, trade_date: date, symbol: str, model_version: str) -> list[dict]:
    return db.list_paper_trade_results(
        trade_date=trade_date, statuses=("PLANNED", "OPEN", "CLOSED", "FAILED"), symbol=symbol, model_version=model_version
    )


def fetch_bigday_flag(db, trade_date: date, symbol: str) -> dict | None:
    """The day's BigDayFlag row, or None. Never raises: the email reports a missing flag instead."""
    try:
        from technical_analysis_service.analysis.bigday.flag import load_model

        return db.get_bigday_flag(trade_date, load_model()["flag_version"], symbol)
    except Exception as exc:  # noqa: BLE001
        db.conn.rollback()
        print(f"WARN big-day flag not read: {exc}", file=sys.stderr)
        return None


def fetch_news_csv(trade_date: date, path: str = "csv", filename: str | None = None,
                   what: str = "each article with its Gemini score and seed") -> tuple[bytes | None, str]:
    """Return (csv bytes or None, one-line note for the email body). Never raises."""
    filename = filename or f"news_articles_{trade_date.isoformat()}.csv"
    base = (os.getenv("NEWS_SERVICE_URL") or "").strip().rstrip("/")
    key = (os.getenv("NEWS_API_KEY") or "").strip()
    if not base or not key:
        return None, "News article attachment unavailable: NEWS_SERVICE_URL / NEWS_API_KEY are not set on this service."
    try:
        response = requests.get(f"{base}/v1/signal/{trade_date.isoformat()}/{path}", headers={"X-API-Key": key}, timeout=60)
    except requests.RequestException as exc:
        return None, f"News article attachment unavailable: could not reach the news service ({type(exc).__name__})."
    if response.status_code == 404:
        return None, "News article attachment unavailable: the news service has no stored signal for this date (its 08:30 run may have failed)."
    if response.status_code != 200:
        return None, f"News article attachment unavailable: the news service answered {response.status_code}."
    rows = max(0, response.content.count(b"\n") - 1)
    return response.content, f"Attached: {filename} ({rows} rows: {what})."


def main() -> int:
    parser = argparse.ArgumentParser(description="Send the morning prediction and news-score email.")
    parser.add_argument("--trade-date", default=None, help="Execution date YYYY-MM-DD. Default: today (IST)")
    parser.add_argument("--underlying", default="NIFTY")
    parser.add_argument("--model-version", default="cascade_v1")
    parser.add_argument("--dry-run", action="store_true", help="Print the email instead of sending it")
    args = parser.parse_args()

    if not args.trade_date and skip_if_weekend("Morning email"):
        return 0
    trade_date = date.fromisoformat(args.trade_date) if args.trade_date else _default_trade_date()
    symbol = args.underlying.upper()

    db = get_database_client(get_settings())
    db.connect()
    try:
        summary = fetch_signal_summary(db.conn, symbol, args.model_version, trade_date)
        trades = fetch_trades(db, trade_date, symbol, args.model_version)
        bigday = fetch_bigday_flag(db, trade_date, symbol)
        variant = fetch_variant(db, trade_date, symbol, args.model_version)
    finally:
        db.close()

    csv_bytes, note = fetch_news_csv(trade_date)
    filtered_name = f"news_filtered_{trade_date.isoformat()}.csv"
    filtered_bytes, filtered_note = fetch_news_csv(
        trade_date, "csv/filtered", filtered_name, "every headline left out of the score, with the stage that removed it")
    if filtered_bytes:
        note = f"{note}" + chr(10) + filtered_note
    subject, text, page = build_message(trade_date, symbol, summary, trades, note, bigday, variant)
    if args.dry_run:
        print(subject + "\n\n" + text)
        return 0
    attachments = [(name, data) for name, data in ((f"news_articles_{trade_date.isoformat()}.csv", csv_bytes),
                                                   (filtered_name, filtered_bytes)) if data] or None
    try:
        message_id = mailer.send_email(subject, text, page, attachments)
    except RuntimeError as exc:
        print(f"Email not sent: {exc}", file=sys.stderr)
        return 1
    print(f"Email sent to {', '.join(mailer.recipients())}: {subject} (id {message_id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
