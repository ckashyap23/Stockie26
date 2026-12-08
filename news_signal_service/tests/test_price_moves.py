"""Price-move scoring: an instrument's move over the window is scored directly; market-move headlines on its seed explain it."""
import csv
import io
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.config import SERVICE_ROOT
from app.domain import Article, ImpactJudgement
from app.export import signal_to_csv
from app.pipeline.aggregate import aggregate
from app.pipeline.market_anchor import (
    EXPLAINED_STATUS, PRICE_STATUS, AnchorReading, AnchorRule, apply_price_moves, intensity_for_nifty_move,
)
from app.pipeline.seeds import load_seeds
from app.report import build_seed_report, filter_report
from app.tuning import load_tuning
from app.validate_config import _check_tuning

IST = ZoneInfo("Asia/Kolkata")
SEEDS = {s.seed_id: s for s in load_seeds(SERVICE_ROOT / "data" / "event_seeds.csv")}
W = (datetime(2026, 12, 7, 15, 30, tzinfo=IST), datetime(2026, 12, 8, 8, 30, tzinfo=IST))
SPX = AnchorRule("GLOBAL_RISK", "ES=F", "down", 0.8, seed="R03", nifty_beta=0.35, label="S&P 500 futures")


def _art(i, title):
    return Article(f"a{i}", "Reuters", f"http://x/{i}", title, "", W[0], W[0], "intl", "rss")


def _j(i, seed, direction, intensity, event_status, group="GLOBAL_RISK", status="scored"):
    return ImpactJudgement(f"a{i}", seed, SEEDS[seed].family, direction, 0.8, intensity, "[summary] llm: x", "llm:test",
                           shock_group=group, cluster_id=f"c{i}",
                           details={"status": status, "event_status": event_status, "relation_confidence": 0.9})


def _reading(move, group="GLOBAL_RISK", symbol="ES=F"):
    return AnchorReading(group, symbol, move, 0)


def test_intensity_follows_the_prompt_anchors():
    assert [intensity_for_nifty_move(x) for x in (0, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0)] == [0.0, 0.1, 0.3, 0.5, 0.8, 1.0, 1.0]
    assert intensity_for_nifty_move(-0.35) == pytest.approx(0.38)  # sign-free; halfway-ish between the 0.25 and 0.5 anchors


def test_the_move_is_scored_and_market_move_headlines_explain_it_instead_of_scoring():
    arts = {"a1": _art(1, "Nasdaq falls 1.5% as chipmakers slide"), "a2": _art(2, "Fed signals pause")}
    js = [_j(1, "R03", -1, 0.5, "market_move"), _j(2, "R03", -1, 0.3, "occurred")]
    out, synthetic = apply_price_moves(js, arts, [_reading(-1.0)], [SPX], SEEDS, W)
    headline, event, price = out
    assert headline.details["status"] == EXPLAINED_STATUS and headline.direction == 0 and headline.details["direction_llm"] == -1
    assert event == js[1]  # a discrete event on the same seed still scores
    assert price.details["status"] == PRICE_STATUS and price.direction == -1 and price.intensity == pytest.approx(0.38)
    assert price.shock_group == "GLOBAL_RISK" and price.confidence == 0.8 and price.details["nifty_pct"] == pytest.approx(-0.35)
    assert price.details["evidence"] == "Nasdaq falls 1.5% as chipmakers slide" and "explained by" in price.rationale
    assert synthetic["price:GLOBAL_RISK"].title.startswith("S&P 500 futures -1.00%")


def test_bearish_when_up_flips_the_sign_and_a_small_move_scores_zero_but_still_replaces_headlines():
    oil = AnchorRule("OIL_GEO", "BZ=F", "up", 2.0, seed="E05", nifty_beta=0.05, label="Brent")
    up, _ = apply_price_moves([], {}, [_reading(4.0, "OIL_GEO", "BZ=F")], [oil], SEEDS, W)
    assert up[0].direction == -1 and up[0].intensity == pytest.approx(0.2333)  # Brent +4% x 0.05 = NIFTY -0.2% -> between the 0.1 and 0.25 anchors
    arts = {"a1": _art(1, "Rupee gains 0.26% on softer dollar")}
    fx = AnchorRule("FX_FLOWS", "INR=X", "up", 0.4, seed="R02", nifty_beta=0.3)
    out, _ = apply_price_moves([_j(1, "R02", 0, 0.0, "market_move", group="FX_FLOWS", status="priced_in")], arts,
                               [_reading(-0.26, "FX_FLOWS", "INR=X")], [fx], SEEDS, W)
    assert out[0].details["status"] == EXPLAINED_STATUS  # the price, not the LLM's 'priced in', decides
    assert out[1].direction == 0 and out[1].intensity == 0.0 and "floor" in out[1].rationale  # 0.26 x 0.3 = 0.08% < 0.1%


def test_no_price_means_no_entry_and_headlines_keep_their_scores():
    js = [_j(1, "R03", -1, 0.5, "market_move")]
    for readings in ([], [_reading(None)]):
        out, synthetic = apply_price_moves(js, {"a1": _art(1, "Dow falls")}, readings, [SPX], SEEDS, W)
        assert out == js and synthetic == {}
    check_only = AnchorRule("GLOBAL_RISK", "ES=F", "down", 0.8)  # no seed / beta: contradiction check only
    assert apply_price_moves(js, {}, [_reading(-2.0)], [check_only], SEEDS, W) == (js, {})


def test_price_entries_are_never_discounted_but_headlines_beside_them_are():
    arts = {"a2": _art(2, "Fed signals pause")}
    js, synthetic = apply_price_moves([_j(2, "R03", 1, 0.5, "occurred")], arts, [_reading(-1.0)], [SPX], SEEDS, W)
    arts.update(synthetic)
    plain = aggregate(js, arts, group_mode="breadth").groups[0]
    damped = aggregate(js, arts, group_mode="breadth", prior_groups={"GLOBAL_RISK": [0.9, 0.9, 0.9]}, persistence=0.5,
                       market_implied={"GLOBAL_RISK": -1}, contradiction_factor=0.25)
    rows = {r["article_ids"][0]: r for r in damped.clusters}
    price_counted = aggregate(js, arts, group_mode="breadth").clusters
    assert rows["price:GLOBAL_RISK"]["counted"] == next(r["counted"] for r in price_counted if r["article_ids"] == ["price:GLOBAL_RISK"])
    assert abs(rows["a2"]["counted"]) < abs(next(r["counted"] for r in price_counted if r["article_ids"] == ["a2"]))
    assert damped.groups[0].score < plain.score  # the bullish headline part shrank; the bearish price part did not


def test_price_rows_reach_the_seed_report_and_the_csv():
    arts = {"a1": _art(1, "Nasdaq falls 1.5%")}
    js, synthetic = apply_price_moves([_j(1, "R03", -1, 0.5, "market_move")], arts, [_reading(-1.0)], [SPX], SEEDS, W)
    arts.update(synthetic)
    agg = aggregate(js, arts, group_mode="breadth")
    from app.domain import RelevantArticle
    rel = [RelevantArticle(arts["a1"], "R03", SEEDS["R03"].family, "", 1.0, (), match_confidence=0.7, cluster_id="c1")]
    report = build_seed_report(tuple(SEEDS.values()), rel, js, agg.clusters, {})
    r03 = next(s for s in report if s["seed_id"] == "R03")
    statuses = {a["status"] for a in r03["articles"]}
    assert statuses == {PRICE_STATUS, EXPLAINED_STATUS} and r03["events_scored"] == 1
    price_row = next(a for a in r03["articles"] if a["status"] == PRICE_STATUS)
    assert price_row["headline"].startswith("S&P 500 futures") and price_row["evidence"] == "Nasdaq falls 1.5%"
    assert price_row["contribution"] < 0
    assert {a["status"] for s in filter_report(report, "scored") for a in s["articles"]} == {PRICE_STATUS}
    payload = {"target_date": "2026-12-08", "window_start": "s", "window_end": "e", "score": agg.score, "direction": agg.direction,
               "confidence": agg.confidence, "seeds": report}
    rows = list(csv.DictReader(io.StringIO(signal_to_csv(payload).decode("utf-8-sig"))))
    assert rows[0]["status"] == PRICE_STATUS and rows[0]["provenance"] == "market_data"


def test_shipped_tuning_scores_four_instruments_and_the_validator_rejects_an_unknown_seed(tmp_path):
    rules = {r.group: r for r in load_tuning(SERVICE_ROOT / "data" / "tuning.yaml").anchor_rules}
    assert {g: r.seed for g, r in rules.items()} == {"OIL_GEO": "E05", "GLOBAL_RATES": "R04", "GLOBAL_RISK": "R03", "FX_FLOWS": "R02"}
    assert all(rules[g].nifty_beta > 0 for g in ("OIL_GEO", "GLOBAL_RISK", "FX_FLOWS"))
    assert rules["GLOBAL_RATES"].nifty_beta == 0  # insignificant in the Dec 2026 fit: check only, R04 headlines keep LLM scores
    bad = tmp_path / "tuning.yaml"
    bad.write_text("market_anchor:\n  rules:\n    GLOBAL_RISK: {symbol: ES=F, bearish_when: down, min_move_pct: 0.8, seed: ZZ9, nifty_beta: 0.3}\n",
                   encoding="utf-8")
    errors: list[str] = []
    _check_tuning(bad, errors, [], set(SEEDS))
    assert any("ZZ9" in e for e in errors)
