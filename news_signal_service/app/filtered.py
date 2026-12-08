"""Every headline in the window that does NOT appear in the main articles CSV, with the stage that removed it and why.

Stages, in pipeline order (one row per headline, or per headline x seed for llm_hidden):
  safety_cap        over MAX_ARTICLES_PER_RUN; cut before anything else
  commentary_filter matched a pattern in data/commentary_filters.yaml (broker call, stock pick, wrap, explainer, ...)
  relevance_gate    matched no seed (similarity + keyword boost below the gate, a missing context term, an exclusion cue, ...)
  judge_cap         matched a seed, but the event ranked below the max_events_to_judge cut
  merged_duplicate  same event (dedupe cluster) as a headline that WAS judged; that headline carries the event in the main CSV
  llm_hidden        judged by the LLM but hidden from the relevant view: not_about_seed, commentary, unscored
"""
from __future__ import annotations

from app.domain import Article, ImpactJudgement, RelevantArticle, SeedEvent
from app.pipeline.commentary import CommentaryHit
from app.pipeline.dedupe import EventCluster
from app.report import RELEVANT

STAGES = ("safety_cap", "commentary_filter", "relevance_gate", "judge_cap", "merged_duplicate", "llm_hidden")


def _row(stage: str, reason: str, a: Article, *, seed_id: str = "", event_type: str = "", score: float | str = "",
         judged_headline: str = "", rationale: str = "") -> dict:
    return {"stage": stage, "reason": reason, "headline": a.title, "source": a.source, "url": a.url,
            "published_at": a.published_at.isoformat(), "best_seed_id": seed_id, "best_seed_event_type": event_type,
            "best_match_score": score, "judged_headline": judged_headline, "rationale": rationale}


def build_filtered_report(
    *,
    seeds: dict[str, SeedEvent],
    capped_out: list[Article],
    dropped: list[tuple[Article, CommentaryHit]],
    would_match: dict[str, list[str]],
    clusters: list[EventCluster],
    match_trace: list[dict],
    matched: list[RelevantArticle],
    judged: list[RelevantArticle],
    judgements: list[ImpactJudgement],
) -> list[dict]:
    """`matched` = seed links before the judging cap; `judged` = the links that went to the LLM."""
    def event_type(seed_id: str) -> str:
        seed = seeds.get(seed_id)
        return seed.event_type if seed else ("Unseeded high-impact shock" if seed_id == "U00" else "")

    rows: list[dict] = [_row("safety_cap", "over the per-run article cap", a) for a in capped_out]
    for a, hit in dropped:
        hits = would_match.get(a.article_id, [])
        rows.append(_row("commentary_filter", f"{hit.category}: {hit.pattern}", a, seed_id="; ".join(hits),
                         event_type="; ".join(event_type(s) for s in hits)))

    best_trace: dict[str, dict] = {}
    for t in match_trace:
        cur = best_trace.get(t["article_id"])
        if cur is None or t["confidence"] > cur["confidence"]:
            best_trace[t["article_id"]] = t
    judged_ids = {r.article.article_id for r in judged}
    judged_by_cluster: dict[str, list[str]] = {}
    for r in judged:
        titles = judged_by_cluster.setdefault(r.cluster_id, [])
        if r.article.title not in titles:
            titles.append(r.article.title)
    matched_by_cluster: dict[str, RelevantArticle] = {}
    for r in matched:
        if r.cluster_id not in matched_by_cluster or r.match_confidence > matched_by_cluster[r.cluster_id].match_confidence:
            matched_by_cluster[r.cluster_id] = r

    for c in clusters:
        for m in c.members:
            if m.article_id in judged_ids:
                continue
            t = best_trace.get(m.article_id) or {}
            seed_id, score = t.get("seed_id", ""), t.get("confidence", "")
            if c.cluster_id in judged_by_cluster:
                rows.append(_row("merged_duplicate", "same event as a judged headline", m, seed_id=seed_id,
                                 event_type=event_type(seed_id), score=score, judged_headline=" | ".join(judged_by_cluster[c.cluster_id])))
            elif c.cluster_id in matched_by_cluster:
                link = matched_by_cluster[c.cluster_id]
                rows.append(_row("judge_cap", "event ranked below the max_events_to_judge cut", m, seed_id=link.seed_id,
                                 event_type=event_type(link.seed_id), score=link.match_confidence))
            else:
                reason = t.get("reject_reason") or ("below_gate" if t else "no seed came close")
                gate = t.get("gate")
                if reason == "below_gate" and gate is not None:
                    reason = f"below_gate ({score} < {round(gate, 3)})"
                rows.append(_row("relevance_gate", reason, m, seed_id=seed_id, event_type=event_type(seed_id), score=score))

    by_key = {(r.article.article_id, r.seed_id): r for r in judged}
    for j in judgements:
        status = j.details.get("status", "")
        if status in RELEVANT:
            continue  # already in the main CSV
        r = by_key.get((j.article_id, j.seed_id))
        if r is None:
            continue
        rows.append(_row("llm_hidden", status or "unknown", r.article, seed_id=j.seed_id, event_type=event_type(j.seed_id),
                         score=r.match_confidence, rationale=j.rationale.split("] ", 1)[-1]))

    order = {s: i for i, s in enumerate(STAGES)}
    rows.sort(key=lambda row: (order[row["stage"]], row["published_at"]))
    return rows
