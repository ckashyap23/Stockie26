-- Paper trades of the intraday analysis service. One row per strategy, symbol and trading day, written
-- whether or not the day trades, so every day's decision and inputs can be reviewed.
-- Owned by intraday_analysis_service, the only writer. The technical_analysis_service dashboard
-- reads it (Intraday Strategies and Intraday Paper Trades tabs).

CREATE TABLE IF NOT EXISTS "IntradayPaperTrade" (
    id                bigserial PRIMARY KEY,
    strategy          varchar(40)  NOT NULL,
    symbol            varchar(20)  NOT NULL DEFAULT 'NIFTY',
    trade_date        date         NOT NULL,
    status            varchar(30)  NOT NULL,
    reason            text,
    -- decision inputs (known at 09:45)
    prediction        varchar(20),
    is_expiry_day     boolean,
    bigday_flagged    boolean,
    prev_close        double precision,
    day_open          double precision,
    price_0945        double precision,
    morning_move_pct  double precision,
    range_30m_pct     double precision,
    threshold_pct     double precision,
    direction         varchar(4),
    -- the option
    option_symbol     varchar(60),
    option_type       varchar(2),
    strike            double precision,
    expiry            date,
    lot_size          integer,
    quantity          integer,
    -- entry (14:45) and exit (15:15)
    entry_time        timestamptz,
    entry_spot        double precision,
    entry_bid         double precision,
    entry_ask         double precision,
    entry_price       double precision,
    exit_time         timestamptz,
    exit_spot         double precision,
    exit_bid          double precision,
    exit_ask          double precision,
    exit_price        double precision,
    spot_return_pct   double precision,
    option_return_pct double precision,
    pnl               double precision,
    details           jsonb,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_intraday_paper_trade UNIQUE (strategy, symbol, trade_date)
);

COMMENT ON TABLE "IntradayPaperTrade" IS
    'Paper trades of intraday_analysis_service (e.g. IntradayMomentum): one row per strategy and day.';
COMMENT ON COLUMN "IntradayPaperTrade".status IS
    'SKIPPED_NO_PREDICTION, SKIPPED_PREDICTION, SKIPPED_STRADDLE, SKIPPED_EXPIRY, SKIPPED_SMALL_MOVE, SKIPPED_REVERSED, NO_DATA, PLANNED, OPEN, CLOSED or FAILED';
COMMENT ON COLUMN "IntradayPaperTrade".spot_return_pct IS
    'NIFTY move from entry to exit in the trade''s direction, percent';
