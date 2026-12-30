from datetime import date
from types import SimpleNamespace

import pandas as pd
from technical_analysis_service import dashboard as flask_app

from technical_analysis_service.dashboard import (
    PRODUCTION_DISPLAY_START,
    app,
    format_signal_row,
    load_strategy_definition_map,
    prepare_ui_dataframe,
    production_default_end,
)


def test_production_prediction_display_defaults_to_2026_through_latest_date():
    assert PRODUCTION_DISPLAY_START == date(2026, 1, 1)
    assert production_default_end() == date.today()


def test_analyze_misses_runs_script_and_returns_two_downloads(tmp_path, monkeypatch):
    precision = tmp_path / "NIFTY_in_sample_precision_misses.csv"
    recall = tmp_path / "NIFTY_in_sample_recall_misses.csv"
    precision.write_text("signal_date\n", encoding="utf-8")
    recall.write_text("signal_date\n", encoding="utf-8")
    monkeypatch.setattr(flask_app, "MISS_ANALYSIS_FILES", {
        "precision": precision,
        "recall": recall,
    })
    calls = []
    monkeypatch.setattr("subprocess.run", lambda command, **kwargs: (
        calls.append((command, kwargs)) or SimpleNamespace(returncode=0, stdout="", stderr="")
    ))

    response = app.test_client().post("/production/analyze-misses")

    assert response.status_code == 200
    assert calls[0][0][1:3] == ["-m", "technical_analysis_service.diagnostics.analyze_precision_misses"]
    assert response.get_json()["downloads"] == [
        "/production/analyze-misses/download/precision",
        "/production/analyze-misses/download/recall",
    ]
    download = app.test_client().get("/production/analyze-misses/download/precision")
    assert download.status_code == 200
    assert "attachment" in download.headers["Content-Disposition"]
    assert precision.name in download.headers["Content-Disposition"]


def test_ui_uses_effective_prediction_and_hides_internal_audit_columns():
    source = pd.DataFrame({
        "signal_date": ["2026-07-01"],
        "predicted": ["NO_POSITION"],
        "effective_prediction": ["CALL"],
        "strategy_family": ["ExampleCall"],
        "strategy_type": ["SIGNAL"],
        "strategy_authority": ["SIGNAL"],
        "selected_strategy": ["LONG_CALL"],
    })

    displayed = prepare_ui_dataframe(source)

    assert displayed.loc[0, "Predicted"] == "CALL"
    assert displayed.loc[0, "selected_strategy"] == "LONG_CALL"
    assert not set(displayed.columns).intersection({
        "effective_prediction", "strategy_family", "strategy_type", "strategy_authority",
    })


def test_ui_creates_predicted_column_when_only_effective_value_exists():
    displayed = prepare_ui_dataframe(pd.DataFrame({
        "effective_prediction": ["PUT"],
        "final_prediction": ["NO_POSITION"],
    }))

    assert displayed.columns.tolist() == ["Predicted"]
    assert displayed.loc[0, "Predicted"] == "PUT"


def test_production_row_exposes_prediction_strategy_only():
    displayed = format_signal_row({
        "effective_prediction": "CALL",
        "prediction_strategy": "MomentumDirectional_ContextVotes_StrongExpansionGuard",
        "strength_score": 80,
        "confidence_level": 0.72,
        "max_underlying_up": 1.5,
        "global_us_return_mean": 0.01,
    })

    assert displayed["prediction_strategy"] == "MomentumDirectional_ContextVotes_StrongExpansionGuard"
    assert "global_index_risk" not in displayed
    assert "watched_strategy" not in displayed
    assert "strength" not in displayed
    assert "confidence" not in displayed
    assert "option_symbol" not in displayed
    assert "target_1" not in displayed
    assert "pnl_status" not in displayed
    assert "signal_date" not in displayed
    keys = list(displayed)
    assert keys.index("max_underlying_up") < keys.index("us_ret")


def test_production_filter_form_targets_table_fragment(monkeypatch):
    monkeypatch.setattr(
        flask_app,
        "load_production_signal_rows",
        lambda start, end: ([{
            "signal_date": "2026-07-01",
            "predicted": "CALL",
            "effective_prediction": "CALL",
        }], ""),
    )
    monkeypatch.setattr(flask_app, "load_global_index_window_rows", lambda: ([], ""))
    monkeypatch.setattr(flask_app, "build_production_roster_table", lambda: flask_app.PageTable(
        title="Production Strategies",
        path=None,
        html="",
        rows=0,
    ))

    response = app.test_client().get("/production?predicted=CALL")

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert 'id="production-signal-table-card"' in page
    assert 'class="control-grid production-filter-form"' in page
    assert 'data-fragment-url="/production/table"' in page
    assert "/production/table" in page


def test_production_table_fragment_returns_only_signal_table(monkeypatch):
    seen = {}

    def fake_load(start, end):
        seen["start"] = start
        seen["end"] = end
        return ([{
            "signal_date": "2026-07-01",
            "predicted": "CALL",
            "effective_prediction": "CALL",
        }, {
            "signal_date": "2026-07-02",
            "predicted": "PUT",
            "effective_prediction": "PUT",
        }], "")

    monkeypatch.setattr(flask_app, "load_production_signal_rows", fake_load)

    response = app.test_client().get(
        "/production/table?start=2026-07-01&end=2026-07-15&predicted=CALL"
    )

    assert response.status_code == 200
    fragment = response.get_data(as_text=True)
    assert seen == {"start": date(2026, 7, 1), "end": date(2026, 7, 15)}
    assert fragment.strip().startswith('<section class="table-card" id="production-signal-table-card">')
    assert "<!doctype html>" not in fragment
    assert "<td>CALL</td>" in fragment
    assert "<td>PUT</td>" not in fragment
    assert "(1 rows)" in fragment


def test_strategy_definition_map_loads_canonical_definition(tmp_path, monkeypatch):
    definitions = tmp_path / "strategy_definitions.csv"
    definitions.write_text(
        "record_type,name,definition\n"
        "variant,CustomStrategy,Helpful hover definition.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(flask_app, "STRATEGY_DEFINITION_PATHS", (definitions,))

    tooltip = load_strategy_definition_map()["CustomStrategy"]
    assert "Regime:" not in tooltip
    assert "Family:" not in tooltip
    assert "Helpful hover definition." in tooltip


def test_strategy_definition_map_includes_production_strategy_definitions():
    definitions = load_strategy_definition_map()

    tooltip = definitions["ReversalCall"]
    assert "Family:" not in tooltip
    assert "Type: SIGNAL" in tooltip
    assert "rsi5" in tooltip


def test_strategy_definition_map_lists_only_production_strategies():
    definitions = load_strategy_definition_map()

    assert "MacroDirection" not in definitions
    assert not any("Type: RESEARCH" in tooltip for tooltip in definitions.values())


def test_strategy_definition_map_excludes_strategy_level_global_guard_variants():
    definitions = load_strategy_definition_map()

    assert not any("_Global" in name for name in definitions)


def test_dashboard_includes_global_strategy_definition_tooltip_map(tmp_path, monkeypatch):
    definitions = tmp_path / "strategy_definitions.csv"
    definitions.write_text(
        "record_type,name,family,definition\n"
            "variant,CustomStrategy,ExampleFamily,Helpful hover definition.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(flask_app, "STRATEGY_DEFINITION_PATHS", (definitions,))

    with app.test_request_context():
        page = flask_app.render_dashboard(
            active="trades",
            title="Trades",
            subtitle="",
            controls="",
            tables=[],
            summary="",
            summary_title="",
        )

    assert "Regime:" not in page
    assert "CustomStrategy" in page
    assert "predictionstrategy" in page
    assert "watchedstrategy" not in page


def test_trades_page_omits_redundant_daily_paper_table(monkeypatch):
    monkeypatch.setattr(flask_app, "load_latest_option_next_trade_date", lambda: date(2026, 7, 7))
    monkeypatch.setattr(flask_app, "load_live_executed_trades", lambda: (pd.DataFrame(), None))

    response = app.test_client().get("/trades")

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "Paper Trades For 2026-07-07" not in page
    assert "Daily Paper Trades" in page
    assert "Closed Paper Trades" in page
    assert "Open Paper Trades" in page
    assert "VectorBT Trade Replay" in page


def test_news_score_is_shown_per_trade_date_and_blank_when_missing():
    shown = format_signal_row({"next_trade_date": date(2026, 11, 12), "effective_prediction": "PUT", "news_score": 0.1572, "news_direction": "positive"})
    assert shown["trade_date"] == "2026-11-12" and shown["news_score"] == "+0.16" and shown["news_direction"] == "positive"
    assert format_signal_row({"next_trade_date": date(2026, 1, 5), "effective_prediction": None})["news_score"] == ""
    assert format_signal_row({"news_score": -0.4337})["news_score"] == "-0.43"


def _trade(symbol, status="OPEN"):
    return {"paper_trade_date": "2026-12-28", "trade_status": status, "direction": "CALL",
            "option_symbol": symbol, "quantity": 195, "entry_price": 450.0, "current_price": 460.0,
            "exit_price": None, "gross_pnl": None, "total_charges": 60.0}


def test_trades_page_lists_variant_trades_beside_production(monkeypatch):
    from technical_analysis_service.backtest.vectorbt_trades import data_adapter

    def fake_load(underlying, model_version, mode, as_traded=False):
        symbol = "NIFTY2711225000CE" if model_version.endswith("_vol50k") else "NIFTY2711925150CE"
        return pd.DataFrame([_trade(symbol)])

    monkeypatch.setattr(data_adapter, "load_paper_executed_trades", fake_load)
    df, error = flask_app.load_live_executed_trades()
    assert error == ""
    assert list(df["selection"]) == ["Production", "Variant: prev-day volume >= 50,000"]
    shown = flask_app.prepare_trades_ui_dataframe(df)
    assert list(shown.columns[:3]) == ["Trade Date", "Status", "Selection"]


def test_variant_load_failure_keeps_production_trades(monkeypatch):
    from technical_analysis_service.backtest.vectorbt_trades import data_adapter

    def fake_load(underlying, model_version, mode, as_traded=False):
        if model_version.endswith("_vol50k"):
            raise RuntimeError("boom")
        return pd.DataFrame([_trade("NIFTY2711925150CE")])

    monkeypatch.setattr(data_adapter, "load_paper_executed_trades", fake_load)
    df, error = flask_app.load_live_executed_trades()
    assert list(df["option_symbol"]) == ["NIFTY2711925150CE"]
    assert "variant" in error


def test_tables_show_times_in_ist_even_after_columns_are_renamed():
    df = pd.DataFrame({
        "Entry Time": ["2026-12-30 03:57:36+00:00", None],
        "exit_time": ["2026-12-30 09:40:16+00:00", "2026-12-30 15:10:00"],  # naive = already IST
        "Trade Date": ["2026-12-30", "2026-12-30"],
    })
    html = flask_app.df_to_html(df)
    assert "2026-12-30 09:27:36 IST" in html
    assert "2026-12-30 15:10:16 IST" in html
    assert "2026-12-30 15:10:00 IST" in html
    assert "03:57:36" not in html and "+00:00" not in html


def test_straddle_legs_show_the_quantity_traded_and_no_stop():
    from technical_analysis_service.backtest.vectorbt_trades.data_adapter import as_traded_levels

    # 2026-12-30: both legs bought 260 (4 lots of 65), no target or stop on either leg.
    legs = pd.DataFrame([
        {"quantity": 260, "lot_size": 65, "entry_price": 195.80, "pnl_points": -151.65,
         "total_charges": 92.65, "stored_target_price": None, "stored_stop_price": None},
        {"quantity": 260, "lot_size": 65, "entry_price": 120.00, "pnl_points": 269.65,
         "total_charges": 255.87, "stored_target_price": None, "stored_stop_price": None},
    ])
    out = as_traded_levels(legs)
    assert list(out["lot_count"]) == [4, 4]
    assert list(out["gross_pnl"].round(2)) == [-39429.0, 70109.0]
    assert out["stop_loss_price"].isna().all() and out["target_1_price"].isna().all()


def test_daily_trades_are_listed_newest_first():
    df = pd.DataFrame({
        "Trade Date": ["2026-12-17", "2026-12-30", "2026-12-28", "2026-12-30"],
        "Entry Time": ["2026-12-17 03:57:00+00:00", "2026-12-30 03:57:36+00:00",
                       "2026-12-28 03:57:14+00:00", "2026-12-30 03:58:00+00:00"],
        "Status": ["CLOSED"] * 4,
        "Option": ["a", "b", "c", "d"],
    })
    out = flask_app._paper_trades_with_status(df, "CLOSED")
    assert list(out["Option"]) == ["d", "b", "c", "a"]
