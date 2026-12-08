"""Nov 2026 regime fixes: breadth-aware group scoring, group weights, persistence of standing stories, prompt v6 symmetry and
claims, the rotation seed R05, and the country-allocation keep-list in the commentary filter."""
import json
import math
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from app.config import SERVICE_ROOT
from app.domain import Article, ImpactJudgement
from app.llm.prompt import SYSTEM_PROMPT
from app.pipeline.aggregate import aggregate, persistence_factor
from app.pipeline.commentary import CommentaryFilter
from app.pipeline.orchestrator import prior_group_scores
from app.pipeline.seeds import load_seeds
from app.storage.file_store import FileSignalStore
from app.tuning import build_tuning, load_tuning

IST = ZoneInfo("Asia/Kolkata")
T0 = datetime(2026, 11, 11, 7, 0, tzinfo=IST)
SEEDS = {s.seed_id: s for s in load_seeds(SERVICE_ROOT / "data" / "event_seeds.csv")}
FILTER = CommentaryFilter.load(SERVICE_ROOT / "data" / "commentary_filters.yaml")


def _arts(n):
    # headlines with no shared words, so near-duplicate clustering keeps every item a separate event
    return {f"a{i}": Article(f"a{i}", "S", f"http://x/{i}", " ".join(f"w{i}x{k}" for k in range(5)), "", T0, T0, "intl", "rss")
            for i in range(n)}


def _j(i, direction, intensity, group="OIL_GEO", seed="E05"):
    return ImpactJudgement(f"a{i}", seed, "Energy", direction, 0.9, intensity, "t", "test", shock_group=group, cluster_id=f"e{i}")


def _nov11_oil():
    """11 Nov 2026 in miniature: one strong unverified-style strike claim against a broad 'oil falls' consensus."""
    return [_j(0, -1, 0.6)] + [_j(i, 1, 0.4) for i in range(1, 9)] + [_j(i, -1, 0.3) for i in range(9, 12)]


# --- bucket A: aggregation -------------------------------------------------------------------------------------------------------
def test_breadth_mode_lets_a_broad_consensus_beat_one_strong_opposite_item():
    js, arts = _nov11_oil(), _arts(12)
    assert aggregate(js, arts, group_mode="decay").groups[0].score < 0  # legacy: the single -0.6 claim decides the group
    breadth = aggregate(js, arts, group_mode="breadth").groups[0]
    assert breadth.score > 0 and breadth.unadjusted == pytest.approx(breadth.score)


def test_breadth_mode_keeps_one_strong_item_ahead_of_scattered_weak_noise():
    js = [_j(0, -1, 0.8)] + [_j(i, 1, 0.1) for i in range(1, 6)]  # a real shock and five weak off-topic positives
    assert aggregate(js, _arts(6), group_mode="breadth").groups[0].score < 0


def test_breadth_mode_matches_the_legacy_scale_for_a_single_item_and_grows_slowly_with_echoes():
    one = aggregate([_j(0, 1, 0.5)], _arts(1), group_mode="breadth").groups[0].score
    assert one == pytest.approx(math.tanh(0.5), abs=1e-4)
    two = aggregate([_j(0, 1, 0.5), _j(1, 1, 0.5)], _arts(2), group_mode="breadth").groups[0].score
    ten = aggregate([_j(i, 1, 0.5) for i in range(10)], _arts(10), group_mode="breadth").groups[0].score
    assert one < two < ten < 1.0 and ten - two < two - one + 0.3  # log breadth, not linear
    rows = aggregate([_j(0, 1, 0.5), _j(1, 1, 0.5)], _arts(2), group_mode="breadth").clusters
    assert sum(r["counted"] for r in rows) == pytest.approx(math.atanh(two), abs=1e-3)  # audit rows add up to the group sum


def test_group_weights_scale_a_groups_share_of_the_final_score():
    js, arts = [_j(0, 1, 0.5, group="FX_FLOWS", seed="R01")], _arts(1)
    plain, weighted = aggregate(js, arts), aggregate(js, arts, group_weights={"FX_FLOWS": 1.5})
    assert weighted.score > plain.score and weighted.groups[0].weight == 1.5


def test_persistence_discounts_a_standing_story_but_not_a_reversal():
    assert persistence_factor(-0.6, [-0.8, -0.7, -0.9], 0.5) == pytest.approx(1 - 0.5 * 0.8)
    assert persistence_factor(0.6, [-0.8, -0.7, -0.9], 0.5) == 1.0  # relief after a bearish backdrop is news in full
    assert persistence_factor(-0.6, [], 0.5) == persistence_factor(-0.6, [-0.8], 0.0) == 1.0
    js, arts = [_j(0, -1, 0.7)], _arts(1)
    fresh = aggregate(js, arts, group_mode="breadth", persistence=0.5).groups[0]
    stale = aggregate(js, arts, group_mode="breadth", persistence=0.5, prior_groups={"OIL_GEO": [-0.8, -0.8, -0.8]}).groups[0]
    assert stale.persistence_factor == pytest.approx(0.6) and stale.score == pytest.approx(fresh.score * 0.6, abs=1e-4)
    assert stale.unadjusted == pytest.approx(fresh.score)  # history keeps the undiscounted value


def test_prior_group_scores_reads_previous_stored_weekdays_and_pads_missing_groups(tmp_path):
    store = FileSignalStore(tmp_path)
    store.save(date(2026, 11, 13), {"groups": [{"group": "OIL_GEO", "score": -0.3, "unadjusted": -0.6}]})  # Friday
    store.save(date(2026, 11, 12), {"groups": [{"group": "FX_FLOWS", "score": 0.5}]})
    store.save(date(2026, 11, 16), {"groups": [{"group": "OIL_GEO", "score": -0.9}]})  # the target day itself: never read
    history, days = prior_group_scores(store, date(2026, 11, 16), 3)
    assert days == ["2026-11-13", "2026-11-12"]  # weekend skipped, 11 Nov has no file
    assert history == {"OIL_GEO": [-0.6, 0.0], "FX_FLOWS": [0.0, 0.5]}
    assert prior_group_scores(store, date(2026, 11, 16), 0) == ({}, [])


def test_tuning_ships_breadth_weights_and_persistence_and_rejects_unknown_modes():
    t = load_tuning(SERVICE_ROOT / "data" / "tuning.yaml")
    assert t.agg_group_mode == "breadth" and t.agg_group_weights["FX_FLOWS"] == 1.5 and t.agg_persistence == 0.5
    assert build_tuning({}).agg_group_mode == "breadth"
    with pytest.raises(ValueError):
        build_tuning({"aggregation": {"group_mode": "max"}})


# --- bucket B: prompt, seeds, filter -----------------------------------------------------------------------------------------------
def test_prompt_v6_rates_relief_and_shocks_on_one_scale_and_downgrades_claims_threats_and_levels():
    assert "SYMMETRY" in SYSTEM_PROMPT and "same intensity" in SYSTEM_PROMPT
    assert "unconfirmed claim" in SYSTEM_PROMPT and "Iran claims two fresh" in SYSTEM_PROMPT
    assert "Threats, warnings, ultimatums" in SYSTEM_PROMPT and "holds firm at $115" in SYSTEM_PROMPT
    assert "rotating INTO India" in SYSTEM_PROMPT


def test_rotation_seed_r05_exists_and_global_seeds_carry_the_rotation_exception():
    r05 = SEEDS["R05"]
    assert r05.shock_group == "FX_FLOWS" and r05.priority == "P1" and "overweight India" in r05.aliases
    for sid in ("R03", "A01", "A02"):
        assert "rotating INTO India" in SEEDS[sid].llm_guidance, sid
    assert "local truce" in SEEDS["G03"].guardrail and "SAME intensity" in SEEDS["G03"].llm_guidance


def _headline(title):
    return Article("a", "S", "http://example.com/a", title, "", T0, T0, "india", "rss")


@pytest.mark.parametrize("title", [
    "Goldman Sachs upgrades India to overweight; Dec 27 Nifty target at 28,500",
    "Morgan Stanley raises India to overweight, cuts Taiwan to equal-weight",
    "HSBC moves Indian equities to neutral from overweight",
    "MSCI to raise India's weight in its emerging markets index",
])
def test_country_allocation_calls_are_kept(title):
    assert FILTER.classify(_headline(title)) is None, title


@pytest.mark.parametrize("title", [
    "Jefferies upgrades Infosys to buy, target price Rs 1,900",
    "Motilal Oswal initiates coverage on Zomato with buy rating",
    "Morgan Stanley upgrades India's HDFC Bank to overweight, target price Rs 2,100",
])
def test_single_stock_broker_calls_are_still_dropped(title):
    hit = FILTER.classify(_headline(title))
    assert hit is not None and hit.category == "broker_call", title


# --- bucket C: price anchor --------------------------------------------------------------------------------------------------------
from app.pipeline.market_anchor import AnchorRule, implied_directions, read_market, yahoo_window_change  # noqa: E402

RULES = [AnchorRule("OIL_GEO", "BZ=F", "up", 2.0), AnchorRule("GLOBAL_RISK", "ES=F", "down", 0.8)]
W0, W1 = datetime(2026, 11, 10, 15, 30, tzinfo=IST), datetime(2026, 11, 11, 8, 30, tzinfo=IST)


def test_market_readings_imply_a_nifty_direction_only_past_the_threshold():
    moves = {"BZ=F": -4.1, "ES=F": 0.3}
    readings = read_market(RULES, W0, W1, fetch=lambda s, a, b: moves[s])
    assert implied_directions(readings) == {"OIL_GEO": 1}  # Brent -4% is bullish for India; S&P +0.3% is under the bar
    assert read_market(RULES, W0, W1, fetch=lambda s, a, b: {"BZ=F": 3.0, "ES=F": -1.2}[s])[1].implied == -1


def test_a_failed_price_fetch_never_breaks_the_run():
    def boom(symbol, start, end):
        raise ConnectionError("offline")
    readings = read_market(RULES, W0, W1, fetch=boom)
    assert all(r.move_pct is None and r.implied == 0 for r in readings) and implied_directions(readings) == {}


def test_the_anchor_damps_only_a_group_that_contradicts_its_instrument():
    js, arts = [_j(0, -1, 0.6)], _arts(1)  # oil headlines read bearish
    against = aggregate(js, arts, group_mode="breadth", market_implied={"OIL_GEO": 1}, contradiction_factor=0.25).groups[0]
    agrees = aggregate(js, arts, group_mode="breadth", market_implied={"OIL_GEO": -1}, contradiction_factor=0.25).groups[0]
    assert against.market_factor == 0.25 and against.score == pytest.approx(agrees.score * 0.25, abs=1e-4)
    assert agrees.market_factor == 1.0 and against.unadjusted == agrees.unadjusted
    other = aggregate([_j(0, -1, 0.6, group="GLOBAL_RATES", seed="R04")], arts, market_implied={"OIL_GEO": 1}, contradiction_factor=0.25)
    assert other.groups[0].market_factor == 1.0


def test_yahoo_window_change_uses_the_last_bar_at_or_before_each_end(monkeypatch):
    t0, t1 = int(W0.timestamp()), int(W1.timestamp())
    payload = {"chart": {"result": [{"timestamp": [t0 - 3600, t0, t0 + 3600, t1, t1 + 3600],
                                     "indicators": {"quote": [{"close": [99.0, 100.0, None, 96.0, 50.0]}]}}]}}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return payload

    monkeypatch.setattr("app.pipeline.market_anchor.requests.get", lambda *a, **k: Resp())
    assert yahoo_window_change("BZ=F", W0, W1) == pytest.approx(-4.0)  # 100 -> 96; the bar after the cutoff is ignored


def test_tuning_ships_four_anchor_rules():
    t = load_tuning(SERVICE_ROOT / "data" / "tuning.yaml")
    assert {r.group for r in t.anchor_rules} == {"OIL_GEO", "GLOBAL_RATES", "GLOBAL_RISK", "FX_FLOWS"}
    assert t.anchor_contradiction_factor == 0.25 and build_tuning({}).anchor_rules == ()
