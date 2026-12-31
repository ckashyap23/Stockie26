-- Migration 054: every live quote the paper monitor reads for an open paper trade
--
-- The paper-monitor job (every 5 minutes, 09:30-15:35 IST) fetches a Kite quote for each open paper trade to
-- mark it to market and check its target / stop. PaperTradeResult keeps only the latest mark; this table keeps
-- each one, so stop-loss and exit rules can later be tested on the prices the trades really saw.
--
-- One row per trade and Kite quote time: a quote whose exchange timestamp has not moved since the last run is
-- not stored twice. underlying_price is NIFTY at the same monitor run (null when that read failed).
--
-- Idempotent: safe to run on every connection.

CREATE TABLE IF NOT EXISTS "PaperTradeQuote" (
    id                         bigserial PRIMARY KEY,
    paper_execution_signal_id  bigint NOT NULL REFERENCES "PaperExecutionSignal"(id),
    option_symbol              varchar(100) NOT NULL,
    quote_time                 timestamptz NOT NULL,
    fetched_at                 timestamptz NOT NULL DEFAULT now(),
    last_price                 double precision NOT NULL,
    bid_price                  double precision,
    bid_quantity               integer,
    ask_price                  double precision,
    ask_quantity               integer,
    volume                     bigint,
    open_interest              bigint,
    underlying_price           double precision,
    UNIQUE (paper_execution_signal_id, quote_time)
);

CREATE INDEX IF NOT EXISTS ix_paper_trade_quote_time ON "PaperTradeQuote" (quote_time);
