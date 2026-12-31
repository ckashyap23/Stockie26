from datetime import date, datetime

from technical_analysis_service.scripts.daily_NIFTY.daily_NIFTYoption_snapshot import chain_window, five_minute_snapshot_label


def _inst(strike, expiry, kind="CE"):
    return {"strike": float(strike), "expiry": expiry, "instrument_type": kind}


def test_chain_window_keeps_the_nearest_expiries_and_strikes_around_spot():
    e1, e2, e3 = date(2027, 1, 5), date(2027, 1, 12), date(2027, 1, 27)
    insts = [_inst(k, e, t) for e in (e3, e1, e2) for k in range(24400, 26001, 50) for t in ("CE", "PE")]
    kept = chain_window(insts, 25194.15, strikes_around_spot=600, expiry_count=2)
    assert {i["expiry"] for i in kept} == {e1, e2}
    strikes = sorted({i["strike"] for i in kept})
    assert strikes[0] == 24600 and strikes[-1] == 25750  # within 25194.15 +/- 600
    assert len(kept) == len(strikes) * 2 * 2
    assert chain_window(insts, 25194.15) == insts  # no limits, nothing dropped


def test_five_minute_labels():
    assert five_minute_snapshot_label(datetime(2026, 12, 31, 12, 7, 30)) == "M5_1205"
    assert five_minute_snapshot_label(datetime(2026, 12, 31, 15, 16)) == "CLOSE_1515"
