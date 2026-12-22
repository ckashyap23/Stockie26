"""Compare production option selection with the option-filter variant, trade by trade.

The variant (analysis/optionselection/variants.py) re-runs selection requiring a minimum
previous-session volume. When it picks the same contract as production there is only one
paper trade and it counts for both; when it picks a different contract it has its own
paper trade under its own model_version.

Usage:
    python -m technical_analysis_service.scripts.daily_NIFTY.option_filter_variant_report
    python -m technical_analysis_service.scripts.daily_NIFTY.option_filter_variant_report --start 2026-12-23
"""
from __future__ import annotations

from technical_analysis_service.runtime import load_environment

load_environment()

import argparse
from datetime import date

from technical_analysis_service.analysis.optionselection.variants import MIN_PREV_SESSION_VOLUME, variant_model_version
from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.client_factory import get_database_client

SQL = """
WITH base AS (
    SELECT next_trade_date, primary_buy_token, primary_buy_symbol
    FROM "NiftyOptionSelection"
    WHERE UPPER(symbol) = %(symbol)s AND model_version = %(base)s AND next_trade_date >= %(start)s
), variant AS (
    SELECT next_trade_date, primary_buy_token, primary_buy_symbol, no_trade_reason
    FROM "NiftyOptionSelection"
    WHERE UPPER(symbol) = %(symbol)s AND model_version = %(variant)s AND next_trade_date >= %(start)s
), results AS (
    SELECT s.model_version, s.paper_trade_date, s.option_token, r.return_pct, r.net_return_pct, r.status
    FROM "PaperExecutionSignal" s
    JOIN "PaperTradeResult" r ON r.paper_execution_signal_id = s.id
    WHERE UPPER(s.symbol) = %(symbol)s AND s.model_version IN (%(base)s, %(variant)s)
      AND COALESCE(s.strategy_leg, 'SINGLE') = 'SINGLE' AND s.paper_trade_date >= %(start)s
)
SELECT v.next_trade_date,
       b.primary_buy_symbol, rb.status, rb.return_pct,
       v.primary_buy_symbol, v.no_trade_reason,
       (v.primary_buy_token IS NOT DISTINCT FROM b.primary_buy_token) AS same_pick,
       rv.status, rv.return_pct
FROM variant v
LEFT JOIN base b ON b.next_trade_date = v.next_trade_date
LEFT JOIN results rb ON rb.model_version = %(base)s AND rb.paper_trade_date = v.next_trade_date
                    AND rb.option_token = b.primary_buy_token
LEFT JOIN results rv ON rv.model_version = %(variant)s AND rv.paper_trade_date = v.next_trade_date
                    AND rv.option_token = v.primary_buy_token
WHERE b.primary_buy_token IS NOT NULL OR v.primary_buy_token IS NOT NULL
ORDER BY v.next_trade_date
"""


def _pct(value) -> str:
    return "-" if value is None else f"{float(value) * 100:+.2f}%"


def build_report(rows: list[tuple]) -> list[str]:
    lines = [f"{'date':<11} {'production pick':<22} {'result':>9}   {'variant pick':<22} {'result':>9}"]
    totals = {"base": [], "variant": []}
    differ = 0
    for day, b_sym, b_status, b_ret, v_sym, v_reason, same, v_status, v_ret in rows:
        if same:
            v_sym_text, v_ret = "(same)", b_ret
        else:
            differ += 1
            v_sym_text = v_sym or f"NO_TRADE: {v_reason or '-'}"[:22]
        if b_ret is not None and (b_status or "").upper() == "CLOSED":
            totals["base"].append(float(b_ret))
        variant_closed = (b_status if same else v_status) or ""
        if v_ret is not None and variant_closed.upper() == "CLOSED":
            totals["variant"].append(float(v_ret))
        lines.append(f"{str(day):<11} {b_sym or '-':<22} {_pct(b_ret):>9}   {v_sym_text:<22} {_pct(v_ret):>9}")
    lines.append("")
    lines.append(f"days with a pick: {len(rows)}, picks differ: {differ}")
    for name, values in totals.items():
        if values:
            wins = sum(1 for v in values if v > 0)
            lines.append(f"{name:<8} closed trades {len(values)}, win rate {wins / len(values):.0%}, "
                         f"total return {sum(values) * 100:+.2f}%, average {sum(values) / len(values) * 100:+.2f}%")
        else:
            lines.append(f"{name:<8} no closed trades yet")
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--underlying", default="NIFTY")
    parser.add_argument("--model-version", default="cascade_v1")
    parser.add_argument("--start", default="2026-12-23", help="First paper trade date. Default: 2026-12-23 (variant start)")
    args = parser.parse_args()
    params = {"symbol": args.underlying.upper(), "base": args.model_version,
              "variant": variant_model_version(args.model_version), "start": date.fromisoformat(args.start)}
    db = get_database_client(get_settings())
    db.connect()
    try:
        with db.conn.cursor() as cur:
            cur.execute(SQL, params)
            rows = cur.fetchall()
    finally:
        db.close()
    print(f"Option filter variant {params['variant']}: previous-session volume >= {MIN_PREV_SESSION_VOLUME:,}")
    print("\n".join(build_report(rows)))


if __name__ == "__main__":
    main()
