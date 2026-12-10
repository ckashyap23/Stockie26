-- Migration 051: add US VIX (Yahoo ^VIX daily close) to MacroFactorDaily.
-- Loaded by macro_factor_loader alongside Brent, WTI, US 10Y and USD/INR.
ALTER TABLE "MacroFactorDaily"
    ADD COLUMN IF NOT EXISTS us_vix_close double precision;

COMMENT ON COLUMN "MacroFactorDaily".us_vix_close IS
    'Yahoo ^VIX daily close for the US session dated factor_date.';
