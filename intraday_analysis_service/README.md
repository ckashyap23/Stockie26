# Intraday Analysis Service

NIFTY intraday strategies on 5-minute candles, run as paper trades. It is the third service in the
repository, next to `technical_analysis_service` (daily prediction) and `news_signal_service` (overnight
news score), and it is **self-contained**:
- it imports neither of the other services;
- it has its own jobs, scheduler, settings and requirements;
- it writes only its own table, `IntradayPaperTrade`.

From the shared database it only reads: the daily prediction, 5-minute candles, daily closes, option
instruments, the Kite access token and, if present, the big-day flag.

**Roadmap:** intraday market news joins as another input to the strategies.

## Layout

| Path | What it is |
|---|---|
| `jobs.py` | Registry of scheduled jobs. Run one with `python -m intraday_analysis_service.jobs --job <id>`; list them with `--list`. |
| `scheduler.py` | In-process scheduler that runs every job at its time: `python -m intraday_analysis_service.scheduler`. |
| `live/` | Paper-trade steps: Kite market data (`market.py`), database access (`store.py`) and the IntradayMomentum strategy (`momentum_paper.py`). |
| `signals/` | Opening read and 5-minute candlestick patterns. |
| `backtest/` | Research backtests: once a day, short trades, intraday momentum. |
| `migrations/` | SQL for the service's own table. |
| `scripts/register_windows_tasks.ps1` | Registers the jobs in Windows Task Scheduler. |
| `config.py`, `.env.example`, `requirements.txt` | Settings and dependencies. |

## Running it

Pick one of these; don't use both, although the steps are idempotent so overlap would do no harm:
1. **Windows Task Scheduler:** one task per job, Monday to Friday. Register them with
   `scripts\register_windows_tasks.ps1 -Apply -SignedIn` or `-Apply -PromptForCredentials`.
2. **One process:** `python -m intraday_analysis_service.scheduler`. Start it before 09:46; it stops after
   15:30. Use `--forever` on an always-on host.

**Requirement:** each morning, the technical service's kite-token job must have run, because the access
token comes from `KiteAccessToken`.

**Settings:** the service reads only its own `intraday_analysis_service/.env` (or the file named by
`INTRADAY_ENV_FILE`), never the repository root's `.env`. It needs `SUPABASE_CONN_STR` and `KITE_API_KEY`;
see `.env.example`. No Kite login details are needed. On Railway there is no `.env`: the service's
Variables take its place.

## Hosting on Railway

On Railway the service is a **worker**: no web server, no domain and no health check. The container runs
`python -m intraday_analysis_service.scheduler --forever` (see `Dockerfile` and `railway.json`).

1. **Merge first.** Merge `feature/intraday-analysis` into the branch Railway deploys from (normally `main`).
2. **Create the service.** New service → GitHub repo → this repository. In its settings:
   - Root Directory: `intraday_analysis_service`
   - Config file: `intraday_analysis_service/railway.json` (Railway then builds the `Dockerfile` here)
   - Watch paths: `intraday_analysis_service/**`, so commits to the other services don't redeploy it
3. **Variables:** set `SUPABASE_CONN_STR` and `KITE_API_KEY` only. Copy them, or reference the technical
   service's variables, for example `${{technical-analysis.SUPABASE_CONN_STR}}`. No Volume is needed: all
   state is in the database.
4. **Resources:** about 512 MB of memory is plenty, since the process only wakes at 09:46, 14:45 and 15:15 IST.
5. **Run only one scheduler.** Don't register the Windows tasks in `scripts/` as well.
6. **Check it:**
   - At start-up the logs should show `intraday scheduler started: momentum-plan@09:46, ...`.
   - On the first trading day, look for `job momentum-plan -> {...}` at 09:46, and for a row in
     `IntradayPaperTrade`; the table is created on that first run.

**Requirements:**
- **Kite token:** it comes from `KiteAccessToken`, so the technical service's 07:30 kite-token job
  (Railway or Windows) must run every trading day.
- **Kite access:** the service reads only quotes and historical candles and places no orders, so Kite's
  static-IP rule for orders doesn't apply.
- **Restarts:** after a restart the scheduler doesn't remember which jobs ran that day. Every step is
  idempotent, so a repeated run is harmless, but a restart that spans a job's minutes misses that job.

## Research inputs

1. **Daily prediction**: `NiftyPrediction.effective_prediction` for the trade day (CALL, PUT or NO_POSITION).
2. **Opening read**: gap from the previous official close, and the drift over the first 3 five-minute
   candles (09:15–09:30). The bias is CALL or PUT when the drift is at least 0.2% either way. This
   extends the drift probe, which uses only the first candle.
3. **5-minute candlestick patterns** from the 09:30 candle onward: engulfing, pin bar (hammer or shooting star),
   three in a row (soldiers or crows), inside-bar breakout, morning or evening star, and strong candle
   (a small spike: a near-marubozu at least 1.5x the previous hour's average range).

Intraday market news is planned as a fourth input.

## Backtest

```
python -m intraday_analysis_service.backtest --start 2024-01-01 --end 2026-12-17
```

- **Entries:** each rule trades at most once a day. A pattern completed on candle i is entered at the
  open of candle i+1, from 09:35 to 14:30.
- **Exits:** at the target, at the stop, or at the close of the 15:10 candle. A candle that reaches both
  the target and the stop counts as a stop.
- **Target and stop:** NIFTY moves taken from the optional `NIFTY_TARGET_PCT` and `SL_PCT_EFFECTIVE` in the
  service's `.env` (default 0.006 each), or from `--target-pct` and `--stop-pct`.
- **Samples:** 2024–2025 is used to choose rules; 2026 is kept to check them.
- **Data quality:** days with missing or filled-in candles are skipped and listed in `skipped_days.csv`.
- **Output:** each run writes to `output/<run>/` (gitignored).
- **Settings:** see Running it: the service's own `.env`, or the file named by `INTRADAY_ENV_FILE`.

## Short-trade backtest

```
python -m intraday_analysis_service.backtest.scalp --days no_position
```

- **Settings:** targets and stops of 0.10%, 0.15%, 0.20% and 0.30%, with a longest hold of 15, 30 or
  60 minutes.
- **Trades:** several a day, one at a time.
- **Edge test:** each trade is also simulated in the opposite direction from the same entry. The edge is
  the pattern side's return minus the opposite side's, with a paired t-statistic.
- **Costs:** `avg_net` subtracts `--cost-pct` per trade (default 0.02% of NIFTY).
- **A candle that reaches both the target and the stop:** it counts as a stop (`both_hit` marks it), and
  `avg_best_case` counts it as a target instead.

## Intraday momentum test

```
python -m intraday_analysis_service.backtest.momentum
```

- **Question:** does the morning's move predict the last half hour?
- **Inputs:** previous close to 09:45, open to 09:45, and 14:15 to 14:45.
- **Outcome:** 14:45 to 15:15, and 14:45 to the official close.
- **Groups:** all days, NO_POSITION days, and volatile days (first 30 minutes' range in the top third,
  with the cut-off set on the training years).

## Paper trading: IntradayMomentum

The `live/` jobs write only to the module's own table, `IntradayPaperTrade`. They create it on their first
run; the SQL is in `migrations/001_intraday_paper_trade.sql`. Every trading day gets one row, whether or
not it trades.

| Time | Step | What it does |
|---|---|---|
| 09:46 | `plan` | Reads the daily prediction, today's 5-minute candles 09:15–09:40 (from Kite), the previous official close and the option expiries. It plans a trade only on days with no daily trade (NO_POSITION and no big-day straddle, so the BigDayFlag is not set) that are not NIFTY expiry days and where the morning move is at least 0.25%: CALL if up, PUT if down. |
| 14:45 | `enter` | Checks the morning move still holds: NIFTY above today's open for a CALL, below it for a PUT. If it does, buys the at-the-money option on the nearest expiry after today at the live ask, as many lots as `INTRADAY_CAPITAL_PCT` (required, e.g. `0.5`) of `PAPER_TRADING_CAPITAL` (required, rupees, e.g. `1000000`) buys; if not, records the day as `SKIPPED_REVERSED` with the 14:45 spot. The entry window closes at 14:55. |
| 15:15 | `exit` | Forced exit at the live bid; there is no target or stop. Records the NIFTY move, the option return and the gross P&L, then the charges and net P&L (below). |
| any time | `charges` | Records the charges and net P&L of a closed day whose charges are missing or failed (a retry, or a backfill with `--date`). Not scheduled. |

```
python -m intraday_analysis_service.live.momentum_paper --step plan|enter|exit
python -m intraday_analysis_service.live.momentum_paper --step charges --date 2026-12-21
```

- **Charges:** the exit step prices the round trip (entry BUY and exit SELL, product MIS, at the paper
  fill prices) with Kite's virtual contract note, the same source the daily paper trades use: brokerage,
  STT, exchange and SEBI charges, stamp duty and GST. `pnl` stays the gross P&L; `total_charges`,
  `net_pnl` and `net_return_pct` are added (migration 002). If Kite cannot price it, the trade still
  closes, `charges_status` is FAILED, and the `charges` step can be run later.

- **Retries:** a failed entry or exit leaves the row as it was and exits with code 1, so the scheduled
  job is retried one and two minutes later.
- **Scheduling:** run as the jobs `momentum-plan`, `momentum-enter` and `momentum-exit` (see Running it).
- **Kite login:** the token comes from the `KiteAccessToken` table, which the existing morning
  kite-token job fills.

## Tests

```
python -m pytest intraday_analysis_service
```
