-- Migration 050: add gift_1530 and gift_0855 to GiftNiftySnapshot
--
-- Inputs for the opening-gap research (Model B): the GIFT NIFTY move over the
-- information window from the Indian cash close to the signal cutoff.
--   gift_1530(D) = close of the 15:25-15:30 IST 5m candle on D (cash close)
--   gift_0855(D) = close of the 08:50-08:55 IST 5m candle on D (signal cutoff)
--   gift_window_ret(D) = gift_0855(D) / gift_1530(prev NIFTY trading day) - 1
-- Kite 5m GIFT history starts 2023-11-20; earlier dates stay NULL.
ALTER TABLE "GiftNiftySnapshot"
    ADD COLUMN IF NOT EXISTS gift_1530 double precision,
    ADD COLUMN IF NOT EXISTS gift_0855 double precision;

COMMENT ON COLUMN "GiftNiftySnapshot".gift_1530 IS
    'GIFT NIFTY close at 15:30 IST (15:25 5m candle close) on trade_date.';
COMMENT ON COLUMN "GiftNiftySnapshot".gift_0855 IS
    'GIFT NIFTY close at 08:55 IST (08:50 5m candle close) on trade_date; gap-research cutoff.';
