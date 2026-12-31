"""The paper monitor keeps every live quote it reads (PaperTradeQuote), and a failure there never stops it."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from technical_analysis_service.execution.paper import LiveQuote, monitor_open_paper_trades

IST = timezone(timedelta(hours=5, minutes=30))
TRADE = {"id": 22, "paper_trade_date": "2026-12-30", "option_symbol": "NIFTY2710525450CE", "entry_price": 195.8,
         "lot_size": 65, "quantity": 260, "target_1_price": None, "stop_loss_price": None,
         "prediction_strategy": "BigDayStraddle"}
QUOTE = LiveQuote(symbol="NFO:NIFTY2710525450CE", last_price=136.0, quote_time=datetime(2026, 12, 30, 10, 45, tzinfo=IST),
                  best_bid_price=135.8, best_bid_quantity=650, best_ask_price=136.2, best_ask_quantity=325,
                  raw={"volume": 1234567, "oi": 98765})


def _run(db, kite):
    with patch("technical_analysis_service.execution.paper.get_settings"), \
         patch("technical_analysis_service.execution.paper.get_database_client", return_value=db), \
         patch("technical_analysis_service.execution.paper.KiteClient", return_value=kite), \
         patch("technical_analysis_service.execution.paper.fetch_live_option_quote", return_value=QUOTE):
        return monitor_open_paper_trades(force_eod_exit=False)


def _kite(spot=25310.5):
    kite = Mock()
    kite.kite.quote.return_value = {"NSE:NIFTY 50": {"last_price": spot, "ohlc": {"open": 25322.3}}}
    return kite


def test_each_monitor_read_is_saved_with_nifty():
    db = Mock()
    db.list_open_paper_trades.return_value = [dict(TRADE)]
    result = _run(db, _kite())
    assert result["updated"] == 1
    db.record_paper_trade_quote.assert_called_once_with(22, "NIFTY2710525450CE", QUOTE, 25310.5)


def test_a_failed_save_or_spot_read_never_stops_the_monitor():
    db = Mock()
    db.list_open_paper_trades.return_value = [dict(TRADE)]
    db.record_paper_trade_quote.side_effect = RuntimeError("db hiccup")
    kite = _kite()
    kite.kite.quote.side_effect = RuntimeError("kite down")
    result = _run(db, kite)
    assert result["updated"] == 1 and result["failed"] == 0
    assert db.record_paper_trade_quote.call_args.args[3] is None  # spot unknown
    db.update_paper_trade_mtm.assert_called_once()


def test_no_open_trades_means_no_spot_call():
    db = Mock()
    db.list_open_paper_trades.return_value = []
    kite = _kite()
    _run(db, kite)
    kite.kite.quote.assert_not_called()


def test_quote_row_keeps_volume_oi_and_skips_repeats():
    from technical_analysis_service.data_manager.db.supabase_client import SupabaseDatabaseClient

    client = SupabaseDatabaseClient.__new__(SupabaseDatabaseClient)
    cursor = Mock()
    conn = Mock()
    conn.cursor.return_value.__enter__ = Mock(return_value=cursor)
    conn.cursor.return_value.__exit__ = Mock(return_value=False)
    client._conn = conn
    client.record_paper_trade_quote(22, "NIFTY2710525450CE", QUOTE, 25310.5)
    sql, params = cursor.execute.call_args.args
    assert "ON CONFLICT (paper_execution_signal_id, quote_time) DO NOTHING" in sql
    assert params == (22, "NIFTY2710525450CE", QUOTE.quote_time, 136.0, 135.8, 650, 136.2, 325, 1234567, 98765, 25310.5)
    conn.commit.assert_called_once()


def test_migration_is_idempotent_sql():
    sql = (Path(__file__).resolve().parents[1] / "data_manager" / "db" / "migrations" / "054_paper_trade_quote.sql").read_text()
    assert 'CREATE TABLE IF NOT EXISTS "PaperTradeQuote"' in sql and "CREATE INDEX IF NOT EXISTS" in sql
