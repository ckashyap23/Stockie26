# Database Schema

Supabase/Postgres is the durable store for production data. Local CSVs under
`output/` are reports and developer artifacts.

## Key Tables

| Table | Purpose |
|---|---|
| `SignalFeatureDaily` | Daily NIFTY feature rows used by prediction. |
| `UnderlyingSnapshot` | One daily OHLC row per underlying and trade date. |
| `UnderlyingCandle5m` | One five-minute candle per underlying and candle timestamp. |
| `GlobalIndexOhlc` | Global-index OHLC and return context. |
| `NiftyPrediction` | Production `final_prediction`, guarded `effective_prediction`, strategy metadata, guard reasons, and labels. |
| `NiftyOptionSelection` | Selected option contract and planned entry/exit levels. |
| `OptionInstrument` | Current option-contract master refreshed from Kite. |
| `OptionSnapshot` | Forward-only live option quotes used by paper selection/execution. |
| `OptionSnapshotCalc` | IV and Greeks calculated for live option snapshots. |
| `OptionOhlc` | Forward-only option audit OHLC, unique by instrument/date/interval. |
| `PaperExecutionSignal` | Planned and entered paper signals. `strategy_leg` is `SINGLE` for one-option trades and `CALL`/`PUT` for the two legs of a straddle. |
| `BigDayFlag` | The 09:20 big-day flag for each trade day, written by the morning prediction job whatever the prediction. The prediction itself is unchanged. |
| `PaperOrder` | Simulated entry and OCO order lifecycle. |
| `PaperTradeEvent` | Append-only paper execution event audit. |
| `PaperTradeResult` | Paper/live trade lifecycle result. |

## Schema Contract

- Migrations live under `technical_analysis_service/data_manager/db/migrations/`.
- Upsert helpers should preserve existing durable rows and add new nullable
  fields through migrations or guarded DDL.
- Prediction consumers should use `effective_prediction` for actionable
  direction.
- Research and production backtests grade NIFTY predictions only. Historical
  option selections, snapshots, OHLC, and option PnL are not backtest inputs.
- Option market data is forward-only for paper trading. `OptionOhlc` permits
  one logical row for each option instrument, trade date, and interval,
  regardless of source.
- Production option selection and paper execution accept only predictions whose
  `primary_strategy_type` is `SIGNAL`.
- The `BigDayStraddle` paper strategy is the exception: the paper-entry job opens it
  only when the prediction is `NO_POSITION` and `BigDayFlag` is set. It buys an
  at-the-money CALL and PUT together (two `cascade_v1` rows, `strategy_leg` CALL / PUT)
  and exits both at 15:10 IST with no target or stop.
- Retired prediction columns for regime, drift override, watch promotion, and
  promoted-call entry gating have been dropped from live tables.

These notes describe the local implementation. See [operations.md](operations.md) for the extracted service configuration and scheduling contract.
