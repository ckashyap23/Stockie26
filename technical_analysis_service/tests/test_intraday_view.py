from datetime import date, datetime, timezone

import pandas as pd

from technical_analysis_service import dashboard
from technical_analysis_service import intraday_view as view


def _row(day, status, strategy="IntradayMomentum", **values):
    row = {column: None for column in view.COLUMNS + view.CHARGE_COLUMNS}
    row.update(strategy=strategy, trade_date=date.fromisoformat(day), status=status, **values)
    return row


def _rows():
    return pd.DataFrame([
        _row("2026-12-24", "OPEN", direction="CALL", option_symbol="NIFTY26D3126000CE", quantity=75,
             entry_time=datetime(2026, 12, 24, 9, 15, tzinfo=timezone.utc), entry_price=120.0,
             morning_move_pct=0.41),
        _row("2026-12-23", "CLOSED", direction="PUT", option_symbol="NIFTY26D3125800PE", quantity=75,
             entry_price=100.0, exit_price=110.0, spot_return_pct=0.08, option_return_pct=10.0, pnl=750.0,
             total_charges=50.0, net_pnl=700.0, net_return_pct=700 / 7500 * 100, charges_status="CALCULATED"),
        _row("2026-12-22", "CLOSED", direction="CALL", entry_price=100.0, exit_price=95.0,
             spot_return_pct=-0.05, option_return_pct=-5.0, pnl=-375.0,
             total_charges=40.0, net_pnl=-415.0, charges_status="FAILED"),
        _row("2026-12-21", "SKIPPED_PREDICTION", reason="daily prediction is CALL"),
        _row("2026-12-18", "SKIPPED_EXPIRY"),
        _row("2026-12-17", "FAILED", reason="No Kite access token"),
        _row("2026-12-23", "SKIPPED_SMALL_MOVE", strategy="OtherStrategy"),
    ])


def test_stats_count_each_kind_of_day_and_grade_closed_trades():
    stats = view.strategy_stats(view.filter_rows(_rows(), strategy="IntradayMomentum"))
    assert (stats["days"], stats["planned"], stats["open"], stats["closed"]) == (6, 3, 1, 2)
    assert (stats["skipped"], stats["failed"]) == (2, 1)
    assert stats["skip_reasons"] == {"PREDICTION": 1, "EXPIRY": 1}
    assert stats["direction_right_pct"] == 50.0
    assert stats["win_rate_pct"] == 50.0
    assert stats["total_pnl"] == 375.0
    # only trades whose charges were calculated count towards charges and net P&L
    assert (stats["charged"], stats["total_charges"], stats["total_net_pnl"]) == (1, 50.0, 700.0)


def test_status_filters():
    rows = _rows()
    assert len(view.filter_rows(rows, status="TRADED")) == 3
    assert len(view.filter_rows(rows, status="SKIPPED")) == 3
    assert len(view.filter_rows(rows, status="FAILED")) == 1
    assert len(view.filter_rows(rows, status="OPEN")) == 1


def test_roster_has_one_row_per_strategy():
    roster = view.build_roster(_rows())
    assert roster["Strategy"].tolist() == ["IntradayMomentum", "OtherStrategy"]
    assert roster.loc[0, "Gross P&L"] == "375.00"
    assert (roster.loc[0, "Charges"], roster.loc[0, "Net P&L"]) == ("50.00", "700.00")


def test_trades_tables_split_open_and_closed_and_show_ist_times():
    open_trades = view.build_trades_table(_rows(), "OPEN")
    assert len(open_trades) == 1
    assert open_trades.loc[0, "Entry Time"] == "2026-12-24 14:45 IST"
    closed = view.build_trades_table(_rows(), "CLOSED")
    assert len(closed) == 2
    assert closed.loc[0, ["Gross P&L", "Charges", "Net P&L"]].tolist() == [750.0, 50.0, 700.0]
    assert closed.loc[1, ["Charges", "Net P&L"]].isna().all()   # FAILED charges are not shown as zero


def test_rows_from_before_the_charges_migration_still_render():
    rows = pd.DataFrame([_row("2026-12-23", "CLOSED", entry_price=100.0, exit_price=110.0, pnl=650.0)],
                        columns=view.COLUMNS)
    assert view.build_trades_table(rows, "CLOSED").loc[0, "Gross P&L"] == 650.0
    assert "total net P&L           : n/a" in view.build_summary(rows)


def test_summary_with_no_rows_explains_why():
    assert "No intraday paper-trading rows" in view.build_summary(pd.DataFrame(columns=view.COLUMNS))


def test_intraday_pages_render(monkeypatch):
    monkeypatch.setattr(view, "load_intraday_rows", lambda start, end, symbol="NIFTY": (_rows(), ""))
    client = dashboard.app.test_client()

    page = client.get("/intraday?strategy=IntradayMomentum").get_data(as_text=True)
    assert "Strategy Roster" in page and "Daily Trades" in page and "Summary" in page
    assert "SKIPPED_PREDICTION" in page
    assert "OtherStrategy</td>" not in page

    page = client.get("/trades/intraday").get_data(as_text=True)
    assert "Closed Intraday Trades" in page and "Open Intraday Trades" in page
    assert "NIFTY26D3126000CE" in page
    assert "SKIPPED_PREDICTION" not in page


def test_nav_has_both_paper_trade_tabs(monkeypatch):
    monkeypatch.setattr(view, "load_intraday_rows", lambda start, end, symbol="NIFTY": (pd.DataFrame(columns=view.COLUMNS), ""))
    page = dashboard.app.test_client().get("/intraday").get_data(as_text=True)
    assert ">Intraday Strategies</a>" in page
    assert ">Daily Paper Trades</a>" in page
    assert ">Intraday Paper Trades</a>" in page
    assert ">Trades</a>" not in page


def test_intraday_strategy_has_a_hover_definition():
    assert "IntradayMomentum" in dashboard.load_strategy_definition_map()
