-- Charges and net P&L for intraday paper trades, from Kite's virtual contract note (the same source the
-- daily paper trades use). pnl stays the gross option P&L; net_pnl = pnl - total_charges.

ALTER TABLE "IntradayPaperTrade"
    ADD COLUMN IF NOT EXISTS entry_charges   double precision,
    ADD COLUMN IF NOT EXISTS exit_charges    double precision,
    ADD COLUMN IF NOT EXISTS total_charges   double precision,
    ADD COLUMN IF NOT EXISTS net_pnl         double precision,
    ADD COLUMN IF NOT EXISTS net_return_pct  double precision,
    ADD COLUMN IF NOT EXISTS charges_status  varchar(20),
    ADD COLUMN IF NOT EXISTS charges_detail  jsonb,
    ADD COLUMN IF NOT EXISTS charges_error   text;

COMMENT ON COLUMN "IntradayPaperTrade".pnl IS
    'Gross P&L: (exit price - entry price) x quantity, before charges';
COMMENT ON COLUMN "IntradayPaperTrade".net_pnl IS
    'pnl - total_charges (brokerage, STT, exchange and SEBI charges, stamp duty, GST); set only when charges_status is CALCULATED';
COMMENT ON COLUMN "IntradayPaperTrade".net_return_pct IS
    'net_pnl / (entry price x quantity), percent';
COMMENT ON COLUMN "IntradayPaperTrade".charges_status IS
    'CALCULATED or FAILED; null until the exit step (or the charges step) has run';
COMMENT ON COLUMN "IntradayPaperTrade".charges_detail IS
    'Kite virtual contract note for the entry (BUY) and exit (SELL) orders';
