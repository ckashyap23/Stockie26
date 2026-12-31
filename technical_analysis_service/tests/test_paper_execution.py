from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from technical_analysis_service.execution.paper import (
    LiveQuote,
    capture_paper_order_charges,
    fetch_live_option_quote,
    monitor_open_paper_trades,
    resolve_exit_reason,
    should_force_eod_exit,
    user_force_exit_day,
)
from technical_analysis_service.common.config import (
    get_probe_target_pct,
    get_sl_pct,
    get_sl_pct_for_strategy,
    get_sl_pct_probe,
    get_target_pct,
    get_target_pct_for_strategy,
    normalize_pct,
)
from technical_analysis_service.analysis.optionselection.pipeline import default_target_pcts


class PaperExecutionTests(unittest.TestCase):
    def test_live_quote_uses_depth_snapshot_time_before_last_trade_time(self) -> None:
        timestamp = datetime.now(timezone.utc).replace(microsecond=0)
        last_trade_time = timestamp - timedelta(minutes=1)
        kite = Mock()
        kite.fetch_quote_bulk.return_value = {
            "NFO:NIFTY26JUL23500CE": {
                "last_price": 100.0,
                "timestamp": timestamp,
                "last_trade_time": last_trade_time,
                "depth": {
                    "buy": [{"price": 99.5, "quantity": 65}],
                    "sell": [{"price": 100.5, "quantity": 65}],
                },
            }
        }

        quote = fetch_live_option_quote(kite, "NIFTY26JUL23500CE")

        self.assertEqual(quote.quote_time.astimezone(timezone.utc), timestamp)

    def test_paper_order_charges_are_persisted_and_aggregated(self) -> None:
        db = Mock()
        kite = Mock()
        charge_result = {"charges": {"brokerage": 20.0, "total": 24.5}}
        kite.calculate_order_charges.return_value = [charge_result]

        capture_paper_order_charges(
            db, kite, signal_id=7, paper_order_id=11,
            option_symbol="NIFTY26JUL23500CE", side="BUY",
            quantity=65, fill_price=100.0,
        )

        kite.calculate_order_charges.assert_called_once()
        db.update_paper_order_charges.assert_called_once_with(11, charge_result=charge_result)
        db.refresh_paper_trade_costs.assert_called_once_with(7)

    def test_charge_api_failure_does_not_raise(self) -> None:
        db = Mock()
        kite = Mock()
        kite.calculate_order_charges.side_effect = RuntimeError("charges unavailable")

        capture_paper_order_charges(
            db, kite, signal_id=7, paper_order_id=11,
            option_symbol="NIFTY26JUL23500CE", side="SELL",
            quantity=65, fill_price=105.0,
        )

        db.update_paper_order_charges.assert_called_once_with(
            11, error_message="charges unavailable"
        )
        db.refresh_paper_trade_costs.assert_called_once_with(7)

    def test_target_percentages(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "TARGET_PCT_EFFECTIVE": "3%",
                "SL_PCT_EFFECTIVE": "5%",
            },
            clear=True,
        ):
            self.assertEqual(get_target_pct(), 0.03)
            self.assertEqual(default_target_pcts(), (0.03, None))
            self.assertEqual(get_sl_pct(), 0.05)

    def test_target_percentage_defaults(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(RuntimeError):
                get_target_pct()
            with self.assertRaises(RuntimeError):
                get_sl_pct()

    def test_target_pct_fallback_name_still_works(self) -> None:
        with patch.dict(
            "os.environ",
            {"TARGET_PCT": "4"},
            clear=True,
        ):
            self.assertEqual(get_target_pct(), 0.04)

    def test_all_strategies_use_shared_target_percentage(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "TARGET_PCT_EFFECTIVE": "0.05",
                "SL_PCT_EFFECTIVE": "0.05",
            },
            clear=True,
        ):
            self.assertEqual(get_target_pct(), 0.05)
            self.assertEqual(get_probe_target_pct(), 0.05)
            self.assertEqual(get_target_pct_for_strategy("ReversalPut"), 0.05)
            self.assertEqual(get_target_pct_for_strategy("TrendPullbackCall"), 0.05)
            self.assertEqual(get_sl_pct(), 0.05)
            self.assertEqual(get_sl_pct_probe(), 0.05)
            self.assertEqual(get_sl_pct_for_strategy("ReversalPut"), 0.05)

    def test_normalize_pct_accepts_decimal_and_whole_percent(self) -> None:
        self.assertEqual(normalize_pct(0.05), 0.05)
        self.assertEqual(normalize_pct(5), 0.05)

    def test_target_hit_closes_oco_position(self) -> None:
        trade = {"target_1_price": 110.0, "stop_loss_price": 90.0}
        self.assertEqual(resolve_exit_reason(trade, 121.0), "TARGET_HIT")

    def test_stop_loss_exit(self) -> None:
        trade = {"target_1_price": 110.0, "stop_loss_price": 90.0}
        self.assertEqual(resolve_exit_reason(trade, 89.0), "STOP_LOSS_HIT")

    def test_position_has_no_time_exit_when_paper_force_exit_is_disabled(self) -> None:
        trade = {"target_1_price": 110.0, "stop_loss_price": 90.0}
        self.assertIsNone(resolve_exit_reason(trade, 100.0))

    def test_should_force_eod_exit_after_trade_day_cutoff(self) -> None:
        trade = {"paper_trade_date": "2026-10-13"}

        self.assertFalse(
            should_force_eod_exit(
                trade,
                datetime(2026, 10, 13, 15, 14, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            )
        )
        self.assertTrue(
            should_force_eod_exit(
                trade,
                datetime(2026, 10, 13, 15, 15, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            )
        )
        self.assertTrue(
            should_force_eod_exit(
                trade,
                datetime(2026, 10, 14, 9, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            )
        )

    @patch("technical_analysis_service.execution.paper.fetch_live_option_quote")
    @patch("technical_analysis_service.execution.paper.KiteClient")
    @patch("technical_analysis_service.execution.paper.get_database_client")
    @patch("technical_analysis_service.execution.paper.get_settings")
    def test_target_touch_advances_cascade_without_closing(
        self,
        get_settings_mock,
        get_database_client_mock,
        kite_client_mock,
        fetch_quote_mock,
    ) -> None:
        db = Mock()
        get_database_client_mock.return_value = db
        db.list_open_paper_trades.return_value = [{
            "id": 7,
            "option_symbol": "NIFTY26JUL23500CE",
            "entry_price": 100.0,
            "lot_size": 65,
            "quantity": 65,
            "target_1_price": 110.0,
            "stop_loss_price": 90.0,
        }]
        fetch_quote_mock.return_value = LiveQuote(
            symbol="NFO:NIFTY26JUL23500CE",
            last_price=111.0,
            quote_time=datetime(2026, 7, 1, 9, 30, tzinfo=timezone.utc),
            best_bid_price=111.0,
            best_bid_quantity=65,
            best_ask_price=112.0,
            best_ask_quantity=65,
            raw={},
        )
        db.ratchet_paper_trade_targets.return_value = SimpleNamespace(
            target_price=120.0,
            stop_loss_price=99.0,
        )

        result = monitor_open_paper_trades()

        self.assertEqual(result["cascaded"], 1)
        self.assertEqual(result["closed"], 0)
        db.trigger_paper_oco_target.assert_called_once()
        db.create_paper_oco_orders.assert_called_once_with(
            signal_id=7,
            quantity=65,
            target_price=120.0,
            stop_loss_price=99.0,
        )
        db.close_paper_trade.assert_not_called()
        db.fill_paper_oco_exit.assert_not_called()

    @patch("technical_analysis_service.execution.paper.capture_paper_order_charges")
    @patch("technical_analysis_service.execution.paper.fetch_live_option_quote")
    @patch("technical_analysis_service.execution.paper.KiteClient")
    @patch("technical_analysis_service.execution.paper.get_database_client")
    @patch("technical_analysis_service.execution.paper.get_settings")
    def test_eod_force_exit_closes_open_trade(
        self,
        get_settings_mock,
        get_database_client_mock,
        kite_client_mock,
        fetch_quote_mock,
        capture_charges_mock,
    ) -> None:
        db = Mock()
        get_database_client_mock.return_value = db
        db.list_open_paper_trades.return_value = [{
            "id": 7,
            "paper_trade_date": "2026-10-13",
            "option_symbol": "NIFTY26JUL23500CE",
            "entry_price": 100.0,
            "lot_size": 65,
            "quantity": 65,
            "target_1_price": 110.0,
            "stop_loss_price": 90.0,
        }]
        db.insert_paper_order.return_value = 42
        fetch_quote_mock.return_value = LiveQuote(
            symbol="NFO:NIFTY26JUL23500CE",
            last_price=101.0,
            quote_time=datetime(2026, 10, 13, 15, 29, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            best_bid_price=101.0,
            best_bid_quantity=65,
            best_ask_price=102.0,
            best_ask_quantity=65,
            raw={},
        )

        result = monitor_open_paper_trades()

        self.assertEqual(result["closed"], 1)
        db.insert_paper_order.assert_called_once()
        db.cancel_open_paper_oco_orders.assert_called_once_with(7)
        db.close_paper_trade.assert_called_once()
        self.assertEqual(db.close_paper_trade.call_args.kwargs["exit_reason"], "EOD_FORCE_EXIT")
        self.assertEqual(db.close_paper_trade.call_args.kwargs["exit_price"], 101.0)
        capture_charges_mock.assert_called_once()


    @staticmethod
    def _quote(symbol, bid):
        return LiveQuote(
            symbol=f"NFO:{symbol}", last_price=bid + 0.5,
            quote_time=datetime(2026, 12, 30, 13, 50, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            best_bid_price=bid, best_bid_quantity=65, best_ask_price=bid + 1, best_ask_quantity=65, raw={},
        )

    @staticmethod
    def _straddle():
        legs = [{"id": i, "symbol": "NIFTY", "option_symbol": sym, "entry_price": entry, "lot_size": 65,
                 "quantity": 260, "target_1_price": None, "stop_loss_price": None}
                for i, sym, entry in ((30, "NIFTY2710525450CE", 195.8), (31, "NIFTY2710525450PE", 120.0))]
        variant = {"id": 32, "symbol": "NIFTY", "option_symbol": "NIFTY2711225000CE", "entry_price": 455.6,
                   "lot_size": 65, "quantity": 195, "target_1_price": 600.0, "stop_loss_price": 400.0}
        return legs + [variant]

    @patch("technical_analysis_service.execution.paper._monitor_spot", return_value=25150.0)
    @patch("technical_analysis_service.execution.paper.capture_paper_order_charges")
    @patch("technical_analysis_service.execution.paper.fetch_live_option_quote")
    @patch("technical_analysis_service.execution.paper.KiteClient")
    @patch("technical_analysis_service.execution.paper.get_database_client")
    @patch("technical_analysis_service.execution.paper.get_settings")
    def test_user_exit_closes_every_open_trade_of_the_day_at_its_bid(
        self, get_settings_mock, get_database_client_mock, kite_client_mock, fetch_quote_mock,
        capture_charges_mock, spot_mock,
    ) -> None:
        db = Mock()
        get_database_client_mock.return_value = db
        db.list_open_paper_trades_on.return_value = self._straddle()
        db.insert_paper_order.side_effect = [101, 102, 103]
        bids = {"NIFTY2710525450CE": 44.15, "NIFTY2710525450PE": 389.65, "NIFTY2711225000CE": 541.35}
        fetch_quote_mock.side_effect = lambda kite, sym, max_stale_seconds: self._quote(sym, bids[sym])

        result = user_force_exit_day(date(2026, 12, 30))

        db.list_open_paper_trades_on.assert_called_once_with(date(2026, 12, 30))
        self.assertEqual([c["exit_price"] for c in result["closed"]], [44.15, 389.65, 541.35])
        self.assertEqual(result["failed"], [])
        closes = db.close_paper_trade.call_args_list
        self.assertEqual([c.kwargs["signal_id"] for c in closes], [30, 31, 32])
        self.assertTrue(all(c.kwargs["exit_reason"] == "USER_FORCE_EXIT" for c in closes))
        self.assertEqual([c.kwargs["entry_price"] for c in closes], [195.8, 120.0, 455.6])
        self.assertEqual([c.kwargs["quantity"] for c in db.insert_paper_order.call_args_list], [260, 260, 195])
        self.assertEqual([c.args[0] for c in db.cancel_open_paper_oco_orders.call_args_list], [30, 31, 32])
        self.assertEqual([c.kwargs["paper_order_id"] for c in capture_charges_mock.call_args_list], [101, 102, 103])
        self.assertEqual(db.record_paper_trade_quote.call_count, 3)
        db.close.assert_called_once()

    @patch("technical_analysis_service.execution.paper.capture_paper_order_charges")
    @patch("technical_analysis_service.execution.paper.fetch_live_option_quote")
    @patch("technical_analysis_service.execution.paper.KiteClient")
    @patch("technical_analysis_service.execution.paper.get_database_client")
    @patch("technical_analysis_service.execution.paper.get_settings")
    def test_user_exit_closes_nothing_when_any_quote_fails(
        self, get_settings_mock, get_database_client_mock, kite_client_mock, fetch_quote_mock, capture_charges_mock,
    ) -> None:
        db = Mock()
        get_database_client_mock.return_value = db
        db.list_open_paper_trades_on.return_value = self._straddle()
        fetch_quote_mock.side_effect = [self._quote("NIFTY2710525450CE", 44.15), RuntimeError("Stale quote")]

        with self.assertRaises(RuntimeError):
            user_force_exit_day(date(2026, 12, 30))

        db.insert_paper_order.assert_not_called()
        db.close_paper_trade.assert_not_called()
        db.close.assert_called_once()

    @patch("technical_analysis_service.execution.paper.KiteClient")
    @patch("technical_analysis_service.execution.paper.get_database_client")
    @patch("technical_analysis_service.execution.paper.get_settings")
    def test_user_exit_with_nothing_open_changes_nothing(
        self, get_settings_mock, get_database_client_mock, kite_client_mock,
    ) -> None:
        db = Mock()
        get_database_client_mock.return_value = db
        db.list_open_paper_trades_on.return_value = []

        result = user_force_exit_day(date(2026, 12, 30))

        self.assertEqual(result["closed"], [])
        kite_client_mock.assert_not_called()
        db.close_paper_trade.assert_not_called()

if __name__ == "__main__":
    unittest.main()
