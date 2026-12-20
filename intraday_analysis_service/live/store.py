"""Database access for the paper-trade jobs.

Reads: NiftyPrediction, UnderlyingSnapshot, OptionInstrument and (if it exists) BigDayFlag.
Writes: only IntradayPaperTrade, the module's own table.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from psycopg2.extras import Json, RealDictCursor

MIGRATION = Path(__file__).resolve().parent.parent / "migrations" / "001_intraday_paper_trade.sql"

COLUMNS = (
    "status", "reason", "prediction", "is_expiry_day", "bigday_flagged", "prev_close", "day_open", "price_0945",
    "morning_move_pct", "range_30m_pct", "threshold_pct", "direction", "option_symbol", "option_type", "strike",
    "expiry", "lot_size", "quantity", "entry_time", "entry_spot", "entry_bid", "entry_ask", "entry_price",
    "exit_time", "exit_spot", "exit_bid", "exit_ask", "exit_price", "spot_return_pct", "option_return_pct", "pnl",
    "details",
)


class Store:
    def __init__(self, conn, symbol: str = "NIFTY", model_version: str = "cascade_v1"):
        self.conn = conn
        self.symbol = symbol
        self.model_version = model_version

    def ensure_table(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(MIGRATION.read_text(encoding="utf-8"))

    # --- own table ---------------------------------------------------------------------------------
    def get(self, strategy: str, day: date) -> dict | None:
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT * FROM "IntradayPaperTrade" WHERE strategy=%s AND symbol=%s AND trade_date=%s',
                        (strategy, self.symbol, day))
            row = cur.fetchone()
        return dict(row) if row else None

    def save(self, strategy: str, day: date, **fields: Any) -> None:
        """Insert the day's row, or update the given fields of it."""
        unknown = set(fields) - set(COLUMNS)
        if unknown:
            raise ValueError(f"unknown columns: {sorted(unknown)}")
        if "details" in fields and fields["details"] is not None:
            fields["details"] = Json(fields["details"])
        cols = list(fields)
        sql = (f'INSERT INTO "IntradayPaperTrade" (strategy, symbol, trade_date, {", ".join(cols)}) '
               f'VALUES (%s, %s, %s, {", ".join(["%s"] * len(cols))}) '
               f'ON CONFLICT ON CONSTRAINT uq_intraday_paper_trade DO UPDATE SET '
               + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols) + ", updated_at = now()")
        with self.conn.cursor() as cur:
            cur.execute(sql, (strategy, self.symbol, day, *fields.values()))

    # --- shared tables, read only ------------------------------------------------------------------
    def prediction(self, day: date) -> str | None:
        with self.conn.cursor() as cur:
            cur.execute('SELECT effective_prediction FROM "NiftyPrediction" '
                        'WHERE symbol=%s AND model_version=%s AND next_trade_date=%s',
                        (self.symbol, self.model_version, day))
            row = cur.fetchone()
        return (row[0] or "NO_POSITION") if row else None

    def prev_close(self, day: date) -> float | None:
        with self.conn.cursor() as cur:
            cur.execute('SELECT close_price FROM "UnderlyingSnapshot" WHERE underlying=%s AND trade_date < %s '
                        'ORDER BY trade_date DESC LIMIT 1', (self.symbol, day))
            row = cur.fetchone()
        return float(row[0]) if row and row[0] else None

    def option_instruments(self, day: date) -> list[dict]:
        """Options expiring on or after `day` (one row per instrument token, kept up to date by the
        existing option-instruments job)."""
        with self.conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('''SELECT tradingsymbol, strike, expiry, instrument_type, lot_size
                           FROM "OptionInstrument"
                           WHERE underlying=%s AND expiry >= %s AND instrument_type IN ('CE', 'PE')''',
                        (self.symbol, day))
            return [dict(r) for r in cur.fetchall()]

    def bigday_flagged(self, day: date) -> bool | None:
        with self.conn.cursor() as cur:
            cur.execute("SELECT to_regclass('\"BigDayFlag\"') IS NOT NULL")
            if not cur.fetchone()[0]:
                return None
            cur.execute('SELECT flagged FROM "BigDayFlag" WHERE symbol=%s AND trade_date=%s AND status=%s '
                        'ORDER BY flag_version DESC LIMIT 1', (self.symbol, day, "SCORED"))
            row = cur.fetchone()
        return bool(row[0]) if row else None
