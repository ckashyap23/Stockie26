-- Migration 052: big-day flag and long-straddle paper legs
--
-- BigDayFlag: one row per trade day and flag version, written by the morning prediction job (~09:24 IST)
--   next to the day's NiftyPrediction row. It does not change the prediction: the daily prediction stays
--   CALL / PUT / NO_POSITION. Paper entry reads both; a NO_POSITION day with flagged = true gets a
--   BigDayStraddle paper trade. Rows are written whatever the prediction, so the flag's hit rate can be
--   measured on every trade day.
--
-- PaperExecutionSignal.strategy_leg: a straddle is two paper signals on the same day (CALL leg + PUT leg).
--   Existing single-option signals keep strategy_leg = 'SINGLE', so their uniqueness is unchanged.
--
-- Idempotent: safe to run on every connection.

CREATE TABLE IF NOT EXISTS "BigDayFlag" (
    symbol          varchar(50)  NOT NULL DEFAULT 'NIFTY',
    trade_date      date         NOT NULL,
    flag_version    varchar(50)  NOT NULL,
    signal_date     date,
    score           double precision,
    threshold       double precision NOT NULL,
    flagged         boolean      NOT NULL DEFAULT false,
    status          varchar(30)  NOT NULL,
    missing_inputs  text,
    inputs_json     jsonb,
    computed_at     timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT pk_big_day_flag PRIMARY KEY (symbol, trade_date, flag_version)
);

COMMENT ON TABLE "BigDayFlag" IS
    'Big-day flag scored at 09:20 IST: will NIFTY get >= 0.6% from its open (either way) before 15:10?';
COMMENT ON COLUMN "BigDayFlag".status IS
    'SCORED, or MISSING_INPUTS (not scored, never flagged).';

ALTER TABLE "PaperExecutionSignal"
    ADD COLUMN IF NOT EXISTS strategy_leg varchar(10) NOT NULL DEFAULT 'SINGLE';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = '"PaperExecutionSignal"'::regclass
          AND conname = 'uq_paper_execution_signal'
          AND pg_get_constraintdef(oid) LIKE '%strategy_leg%'
    ) THEN
        ALTER TABLE "PaperExecutionSignal" DROP CONSTRAINT IF EXISTS uq_paper_execution_signal;
        ALTER TABLE "PaperExecutionSignal" ADD CONSTRAINT uq_paper_execution_signal UNIQUE
            (symbol, model_version, signal_trade_date, paper_trade_date, paper_platform, strategy_leg);
    END IF;
END $$;
