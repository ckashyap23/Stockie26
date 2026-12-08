"""Step 5 - roll event-cluster judgements up into one signed news score.

Formula (all quantities are uncalibrated scores, not probabilities or % moves)
-------
1. Cluster near-duplicate judgements per seed event (a syndicated story is one event).
2. cluster_signal = direction * intensity. Confidence is a *gate*, not a multiplier: a cluster below
   `min_confidence`, or with |signal| below `min_signal`, contributes exactly zero. Confidence is
   reported separately.
3. Correlated channels: seeds sharing a `shock_group` (an attack, an oil jump and a global selloff
   are one shock) are combined into one group score, by `group_mode`:
   - "breadth" (default in tuning.yaml): intensity-weighted mean of the group's signals,
     sum(s*|s|) / sum(|s|), times (1 + ln n). Strong items count more but cannot outvote a broad
     opposite consensus (19 "oil falls" items beat 7 "tanker struck" claims), and agreeing echoes add
     only logarithmically. group_score = tanh(that).
   - "decay" (legacy): clusters ranked by |signal|, the k-th counts `decay**k`; the single strongest
     item dominates. group_score = tanh(discounted sum).
3b. Persistence (optional): a group pointing the same way as its mean over the previous days is a
   standing story the market already holds, so it counts (1 - persistence * |prior mean|) of itself.
3c. Market anchor (optional, app/pipeline/market_anchor.py): when the group's own instrument moved clearly the OTHER way over the
   window (Brent -5% while oil headlines read bearish), the group counts `contradiction_factor` of itself.
3d. Price entries (details.status "price_move", app/pipeline/market_anchor.py) are the market's own move, not a headline: persistence
   and the anchor never discount them. In a group holding one, the factors multiply only the headline part of the pre-tanh sum:
   group_score = tanh(price part + factor * headline part). Groups without a price entry keep tanh(sum) * factor.
4. raw   = sum(group_weight * group_score)       (weights default 1.0; tuning.yaml aggregation.group_weights)
5. score = tanh(raw / scale)                      in (-1, 1); sign = indicated NIFTY direction
   magnitude (uncalibrated) = |score|
The mapping from score to an expected return is a separate, calibrated step (app/calibration).
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field

from app.domain import Article, FamilySignal, GroupSignal, ImpactJudgement

_TOKEN = re.compile(r"[a-z0-9]{3,}")


@dataclass
class AggregateResult:
    score: float = 0.0
    magnitude: float = 0.0
    direction: str = "neutral"
    confidence: float = 0.0
    families: list[FamilySignal] = field(default_factory=list)
    groups: list[GroupSignal] = field(default_factory=list)
    cluster_count: int = 0
    clusters: list[dict] = field(default_factory=list)  # per-cluster audit rows (incl. gated-out ones)


def _tokens(title: str) -> frozenset[str]:
    return frozenset(_TOKEN.findall(title.lower()))


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def cluster_judgements(
    judgements: list[ImpactJudgement],
    articles_by_id: dict[str, Article],
    threshold: float = 0.6,
) -> list[list[ImpactJudgement]]:
    """Greedy title-similarity clustering within each seed event."""
    by_seed: dict[str, list[ImpactJudgement]] = defaultdict(list)
    for judgement in judgements:
        by_seed[judgement.seed_id].append(judgement)
    clusters: list[list[ImpactJudgement]] = []
    for group in by_seed.values():
        local: list[tuple[frozenset[str], list[ImpactJudgement]]] = []
        for judgement in group:
            tokens = _tokens(articles_by_id[judgement.article_id].title)
            for rep_tokens, members in local:
                if _jaccard(tokens, rep_tokens) >= threshold:
                    members.append(judgement)
                    break
            else:
                local.append((tokens, [judgement]))
        clusters.extend(members for _, members in local)
    return clusters


def cluster_signal(members: list[ImpactJudgement]) -> tuple[float, float]:
    """(signed signal = direction * intensity, mean confidence). Confidence is NOT folded into the signal."""
    weight = sum(m.confidence for m in members)
    if weight <= 0:
        return 0.0, 0.0
    direction = sum(m.direction * m.confidence for m in members) / weight
    intensity = max(m.intensity for m in members)
    return direction * intensity, weight / len(members)


def persistence_factor(score: float, prior: list[float], persistence: float) -> float:
    """Share of a group's score that is news rather than a standing backdrop.

    `prior` = the group's (unadjusted) scores on the previous days; a day with no evidence for the group counts 0.
    Same direction as the prior mean -> 1 - persistence * min(1, |prior mean|); a reversal or no history -> 1.0.
    """
    if not persistence or not prior or not score:
        return 1.0
    mean = sum(prior) / len(prior)
    if mean == 0 or (mean > 0) != (score > 0):
        return 1.0
    return 1.0 - persistence * min(1.0, abs(mean))


def aggregate(
    judgements: list[ImpactJudgement],
    articles_by_id: dict[str, Article],
    group_weights: dict[str, float] | None = None,
    scale: float = 3.0,
    neutral_band: float = 0.05,
    min_confidence: float = 0.0,
    min_signal: float = 0.0,
    group_decay: float = 0.5,
    event_secondary_weight: float = 1.0,
    group_mode: str = "decay",
    prior_groups: dict[str, list[float]] | None = None,
    persistence: float = 0.0,
    market_implied: dict[str, int] | None = None,
    contradiction_factor: float = 1.0,
) -> AggregateResult:
    weights = group_weights or {}
    prior_groups = prior_groups or {}
    market_implied = market_implied or {}
    clusters = cluster_judgements(judgements, articles_by_id)

    # one audit row per cluster, including ones the gate zeroed
    rows: list[dict] = []
    for members in clusters:
        raw_signal, confidence = cluster_signal(members)
        gated = confidence < min_confidence or abs(raw_signal) < min_signal
        rows.append({
            "seed_id": members[0].seed_id, "family": members[0].family,
            "group": members[0].shock_group or members[0].seed_id,
            "article_ids": [m.article_id for m in members],
            "raw_signal": round(raw_signal, 4), "confidence": round(confidence, 4),
            "gated_to_zero": bool(raw_signal) and gated,
            "signal": 0.0 if gated else raw_signal,
            "event_id": members[0].cluster_id, "event_weight": 1.0,
            "rank_in_group": None, "decay_weight": None, "counted": 0.0,
            "price": members[0].details.get("status") == "price_move",
        })

    # One event = one full signal. An event (dedupe cluster) judged under several seeds counts its strongest seed in full and each
    # further seed at `event_secondary_weight` per rank (the same story must not enter twice through different shock groups).
    by_event: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row["signal"] and row["event_id"]:
            by_event[row["event_id"]].append(row)
    for event_rows in by_event.values():
        for rank, row in enumerate(sorted(event_rows, key=lambda r: abs(r["signal"]), reverse=True)):
            row["event_weight"] = event_secondary_weight ** rank
            row["signal"] *= row["event_weight"]

    by_group: dict[str, list[dict]] = defaultdict(list)
    by_family: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for row in rows:
        if row["signal"]:
            by_group[row["group"]].append(row)
            by_family[row["family"]].append((row["signal"], row["seed_id"]))

    groups: list[GroupSignal] = []
    raw = 0.0
    for group, items in by_group.items():
        ranked = sorted(items, key=lambda r: abs(r["signal"]), reverse=True)
        exact: dict[int, float] = {}  # unrounded contributions (row["counted"] is rounded for the audit)
        if group_mode == "breadth":
            total_abs = sum(abs(r["signal"]) for r in ranked)
            breadth = 1.0 + math.log(len(ranked))
            for k, row in enumerate(ranked):
                share = abs(row["signal"]) / total_abs * breadth  # weight of this item in the group's (pre-tanh) sum
                row["rank_in_group"], row["decay_weight"] = k, round(share, 4)
                exact[id(row)] = row["signal"] * share
                row["counted"] = round(exact[id(row)], 4)
        else:
            for k, row in enumerate(ranked):
                row["rank_in_group"], row["decay_weight"] = k, group_decay ** k
                exact[id(row)] = row["signal"] * group_decay ** k
                row["counted"] = round(exact[id(row)], 4)
        price_part = sum(exact[id(r)] for r in ranked if r["price"])
        headline_part = sum(exact[id(r)] for r in ranked if not r["price"])
        unadjusted = math.tanh(price_part + headline_part)
        stale = persistence_factor(unadjusted, prior_groups.get(group, []), persistence)
        implied = market_implied.get(group, 0)
        anchor = contradiction_factor if implied and unadjusted and (unadjusted > 0) != (implied > 0) else 1.0
        factor = stale * anchor
        if not any(r["price"] for r in ranked):
            group_score = unadjusted * factor
            if factor != 1.0:
                for row in ranked:
                    row["counted"] = round(row["counted"] * factor, 4)
        else:
            group_score = math.tanh(price_part + factor * headline_part)
            for row in ranked:
                if not row["price"]:
                    row["counted"] = round(row["counted"] * factor, 4)
        raw += weights.get(group, 1.0) * group_score
        groups.append(GroupSignal(group, round(group_score, 4), round(sum(r["signal"] for r in ranked), 4), [r["seed_id"] for r in ranked],
                                  unadjusted=round(unadjusted, 4), persistence_factor=round(stale, 4),
                                  weight=weights.get(group, 1.0), market_factor=anchor))
    groups.sort(key=lambda g: abs(g.score), reverse=True)

    families = [
        FamilySignal(
            family, round(math.tanh(sum(s for s, _ in items)), 4), len(items), len(items),
            [seed for _, seed in sorted(items, key=lambda it: abs(it[0]), reverse=True)[:3]],
        )
        for family, items in by_family.items()
    ]
    families.sort(key=lambda f: abs(f.score), reverse=True)

    score = math.tanh(raw / scale) if scale else 0.0
    direction = "neutral" if abs(score) < neutral_band else ("positive" if score > 0 else "negative")
    live = [(abs(r["signal"]), r["confidence"]) for r in rows if r["signal"]]
    total = sum(w for w, _ in live)
    confidence = sum(w * c for w, c in live) / total if total else 0.0
    return AggregateResult(
        round(score, 4), round(abs(score), 4), direction, round(confidence, 4), families, groups, len(clusters), rows,
    )
