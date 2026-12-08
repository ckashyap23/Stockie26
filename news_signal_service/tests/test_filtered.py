"""The filtered-items report: every headline left out of the main CSV, with the stage that removed it."""
import csv
import io
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import SERVICE_ROOT
from app.domain import Article, ImpactJudgement, RelevantArticle
from app.export import filtered_to_csv
from app.filtered import build_filtered_report
from app.pipeline.commentary import CommentaryHit
from app.pipeline.dedupe import EventCluster
from app.pipeline.seeds import load_seeds

IST = ZoneInfo("Asia/Kolkata")
SEEDS = {s.seed_id: s for s in load_seeds(SERVICE_ROOT / "data" / "event_seeds.csv")}


def _art(i, title, hh=20):
    t = datetime(2026, 12, 7, hh, tzinfo=IST)
    return Article(f"a{i}", "Reuters", f"http://x/{i}", title, "", t, t, "global", "rss", source_id="Reuters")


def _link(a, seed, cluster, conf=0.6):
    return RelevantArticle(a, seed, SEEDS[seed].family, "", 1.0, (), match_confidence=conf, cluster_id=cluster)


def _judgement(a, seed, status):
    return ImpactJudgement(article_id=a.article_id, seed_id=seed, family=SEEDS[seed].family, direction=0, confidence=0.0,
                           intensity=0.0, rationale=f"[summary] llm: {status} - not it", model_name="llm", shock_group="X",
                           cluster_size=1, cluster_sources=1, heavyweights=(), weight_scale=1.0, cluster_id="c", details={"status": status})


def _report():
    capped, broker = _art(1, "capped"), _art(2, "Citi target price for X")
    judged, dup = _art(3, "RBI cuts repo rate"), _art(4, "RBI cuts repo rate by 25 bp")
    cut, offtopic, hidden = _art(5, "Small event"), _art(6, "Cricket score"), _art(7, "Defence deal signed")
    clusters = [EventCluster("c1", judged, (judged, dup)), EventCluster("c2", cut, (cut,)),
                EventCluster("c3", offtopic, (offtopic,)), EventCluster("c4", hidden, (hidden,))]
    trace = [{"article_id": "a6", "seed_id": "M01", "confidence": 0.31, "gate": 0.45, "reject_reason": "below_gate"},
             {"article_id": "a4", "seed_id": "M01", "confidence": 0.7, "gate": 0.45, "reject_reason": ""}]
    j_link, h_link = _link(judged, "M01", "c1", 0.8), _link(hidden, "G07", "c4")
    matched = [j_link, _link(cut, "C01", "c2", 0.46), h_link]
    rows = build_filtered_report(
        seeds=SEEDS, capped_out=[capped], dropped=[(broker, CommentaryHit("broker_call", r"\btarget price\b"))],
        would_match={"a2": ["C01"]}, clusters=clusters, match_trace=trace, matched=matched, judged=[j_link, h_link],
        judgements=[_judgement(judged, "M01", "scored"), _judgement(hidden, "G07", "not_about_seed")])
    return {r["headline"]: r for r in rows}, rows


def test_every_left_out_headline_has_its_stage_and_reason():
    by_title, rows = _report()
    assert "RBI cuts repo rate" not in by_title  # judged and relevant: it is in the main CSV, not here
    assert by_title["capped"]["stage"] == "safety_cap"
    assert by_title["Citi target price for X"]["stage"] == "commentary_filter"
    assert by_title["Citi target price for X"]["reason"].startswith("broker_call") and by_title["Citi target price for X"]["best_seed_id"] == "C01"
    dup = by_title["RBI cuts repo rate by 25 bp"]
    assert dup["stage"] == "merged_duplicate" and dup["judged_headline"] == "RBI cuts repo rate"
    assert by_title["Small event"]["stage"] == "judge_cap" and by_title["Small event"]["best_seed_id"] == "C01"
    gate = by_title["Cricket score"]
    assert gate["stage"] == "relevance_gate" and gate["reason"] == "below_gate (0.31 < 0.45)" and gate["best_seed_id"] == "M01"
    hidden = by_title["Defence deal signed"]
    assert hidden["stage"] == "llm_hidden" and hidden["reason"] == "not_about_seed" and hidden["rationale"].startswith("llm:")
    assert [r["stage"] for r in rows] == ["safety_cap", "commentary_filter", "relevance_gate", "judge_cap", "merged_duplicate", "llm_hidden"]


def test_filtered_csv_carries_the_final_score_and_old_signals_give_a_header_only_file():
    _, rows = _report()
    payload = {"target_date": "2026-12-08", "window_start": "s", "window_end": "e", "score": 0.0, "direction": "neutral",
               "confidence": 0.0, "run_id": "2026-12-08/083008"}
    raw = filtered_to_csv({**payload, "filtered": rows})
    out = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    assert raw.startswith(b"\xef\xbb\xbf") and len(out) == 6 and {r["run_id"] for r in out} == {"2026-12-08/083008"}
    assert filtered_to_csv(payload).decode("utf-8-sig").startswith("target_date,") and filtered_to_csv(payload).count(b"\n") == 1
