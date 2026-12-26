-- Migration 053: macro_risk_off counts each shock once.
-- US 10Y yield z is the anchor; crude and USD/INR enter only through the part of their move the
-- anchor (and, for USD/INR, crude) does not explain, fitted point-in-time on the trailing window.

ALTER TABLE "SignalFeatureDaily"
    ADD COLUMN IF NOT EXISTS crude_ret_5d_orth_z double precision,
    ADD COLUMN IF NOT EXISTS usdinr_ret_5d_orth_z double precision;

COMMENT ON COLUMN "SignalFeatureDaily".crude_ret_5d_orth_z
    IS 'Residual z of crude_ret_5d_z after removing what us10y_chg_5d_z explains (OLS on the previous 2x MACRO_TRAILING_WINDOW sessions), clipped to +/-3.';
COMMENT ON COLUMN "SignalFeatureDaily".usdinr_ret_5d_orth_z
    IS 'Residual z of usdinr_ret_5d_z after removing what us10y_chg_5d_z and crude_ret_5d_z explain (same fit), clipped to +/-3.';
COMMENT ON COLUMN "SignalFeatureDaily".macro_risk_off
    IS 'Weighted score: US 10Y z (0.50) + crude residual z (0.25) + USD/INR residual z (0.25), renormalized over available inputs.';
