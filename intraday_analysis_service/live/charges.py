"""Charges and net P&L of an intraday paper trade, from Kite's virtual contract note.

Kite's charges API (`get_virtual_contract_note`) prices brokerage, STT, exchange and SEBI turnover
charges, stamp duty and GST for orders that were never placed; the daily paper trades use it too.
The round trip is sent as two orders: the entry BUY and the exit SELL, both MIS (intraday), at the
paper fill prices and quantity.
"""
from __future__ import annotations

import json
from typing import Any

PRODUCT = "MIS"


def round_trip_orders(row: dict) -> list[dict]:
    """The entry BUY and exit SELL of a closed row, as Kite charge-calculation orders."""
    qty = int(row["quantity"])
    day = str(row.get("trade_date") or "")
    base = dict(exchange="NFO", tradingsymbol=row["option_symbol"], variety="regular", product=PRODUCT,
                order_type="MARKET", quantity=qty)
    return [
        dict(base, order_id=f"intraday-{day}-entry", transaction_type="BUY", average_price=float(row["entry_price"])),
        dict(base, order_id=f"intraday-{day}-exit", transaction_type="SELL", average_price=float(row["exit_price"])),
    ]


def _total(note: dict) -> float:
    charges = note.get("charges") if isinstance(note, dict) else None
    if not isinstance(charges, dict) or charges.get("total") is None:
        raise ValueError(f"contract note has no charges total: {note!r}"[:300])
    return float(charges["total"])


def _breakdown(note: dict) -> dict[str, Any]:
    c = note["charges"]
    gst = c.get("gst") if isinstance(c.get("gst"), dict) else {}
    return dict(brokerage=c.get("brokerage"), transaction_tax=c.get("transaction_tax"),
                transaction_tax_type=c.get("transaction_tax_type"),
                exchange_turnover_charge=c.get("exchange_turnover_charge"),
                sebi_turnover_charge=c.get("sebi_turnover_charge"), stamp_duty=c.get("stamp_duty"),
                gst=gst.get("total"), total=c.get("total"))


def charge_fields(row: dict, notes: list[dict]) -> dict[str, Any]:
    """Columns to save from the two contract notes (entry first, then exit)."""
    if len(notes) != 2:
        raise ValueError(f"expected 2 contract notes (entry, exit), got {len(notes)}")
    entry, exit_ = _total(notes[0]), _total(notes[1])
    total = entry + exit_
    gross = (float(row["exit_price"]) - float(row["entry_price"])) * int(row["quantity"])
    capital = float(row["entry_price"]) * int(row["quantity"])
    net = gross - total
    return dict(entry_charges=round(entry, 4), exit_charges=round(exit_, 4), total_charges=round(total, 4),
                net_pnl=round(net, 4), net_return_pct=100 * net / capital if capital > 0 else None,
                charges_status="CALCULATED", charges_error=None,
                charges_detail=dict(product=PRODUCT, entry=_breakdown(notes[0]), exit=_breakdown(notes[1]),
                                    raw=json.loads(json.dumps(notes, default=str))))
