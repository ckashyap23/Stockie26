"""Price anchor: check each shock group's headline-derived sign against what the market actually did over the news window.

Headlines are a proxy for prices. In Nov 2026 Brent fell ~20% on US-Iran peace talks while war headlines kept OIL_GEO negative. Here,
for each configured group, the move of one instrument over the window (previous close 15:30 IST -> cutoff) implies a NIFTY direction
(e.g. Brent up = bearish). If the move is at least `min_move_pct` and the group's score points the OTHER way, the group counts only
`contradiction_factor` of itself. An agreeing or small move changes nothing; a failed price fetch changes nothing (and is reported).

Price moves are also SCORED (apply_price_moves): a rule with a `seed` and a `nifty_beta` turns its instrument's move into one
"price_move" entry in its shock group (implied NIFTY move = beta x instrument move, mapped to intensity on the prompt's anchors), every
time a price is available. Headlines the LLM judged as a completed move (event_status "market_move") on that seed stop scoring and are
attached to the entry as its explanation, so the same move is never counted twice and never scores differently just because a feed
did or did not carry the story. Discrete events on the same seed ("RBI intervenes", event_status "occurred") still score. No price
(fetch failed) -> no entry, and the headlines keep their LLM scores.

Rules live in data/tuning.yaml (market_anchor). Prices come from Yahoo Finance's public chart endpoint (hourly bars, no key).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Callable

import requests

from app.domain import Article, ImpactJudgement

log = logging.getLogger(__name__)
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"


@dataclass(frozen=True)
class AnchorRule:
    group: str
    symbol: str
    bearish_when: str  # "up" | "down": which price direction is bad for NIFTY
    min_move_pct: float  # contradiction check only: a smaller move never damps headlines
    seed: str = ""  # market-move seed this price replaces (scored entry + explanation); "" = check only, no entry
    nifty_beta: float = 0.0  # NIFTY % move per 1% instrument move (magnitude; the sign comes from bearish_when)
    label: str = ""  # human name for the CSV ("Brent futures")


@dataclass
class AnchorReading:
    group: str
    symbol: str
    move_pct: float | None  # None = price unavailable
    implied: int  # +1 bullish / -1 bearish for NIFTY / 0 = move too small or unknown
    note: str = ""

    def to_dict(self) -> dict:
        return {"group": self.group, "symbol": self.symbol, "move_pct": self.move_pct, "implied": self.implied, "note": self.note}


PriceFetcher = Callable[[str, datetime, datetime], "float | None"]


def yahoo_window_change(symbol: str, start: datetime, end: datetime, timeout: float = 15.0) -> float | None:
    """% change of `symbol` from its last hourly close at/before `start` to its last close at/before `end`; None if unknown."""
    params = {"period1": int((start - timedelta(days=4)).timestamp()), "period2": int((end + timedelta(hours=1)).timestamp()),
              "interval": "60m", "includePrePost": "true"}
    response = requests.get(YAHOO_CHART.format(symbol=symbol), params=params, timeout=timeout,
                            headers={"User-Agent": "Mozilla/5.0 (news-signal-service)"})
    response.raise_for_status()
    result = (response.json().get("chart") or {}).get("result") or []
    if not result:
        return None
    stamps = result[0].get("timestamp") or []
    closes = ((result[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    bars = [(t, c) for t, c in zip(stamps, closes) if c is not None]

    def last_at(moment: datetime) -> float | None:
        cutoff = moment.timestamp()
        eligible = [c for t, c in bars if t <= cutoff]
        return float(eligible[-1]) if eligible else None

    before, after = last_at(start), last_at(end)
    if not before or after is None:
        return None
    return (after - before) / before * 100


def read_market(rules: list[AnchorRule], start: datetime, end: datetime, fetch: PriceFetcher | None = None) -> list[AnchorReading]:
    """One reading per rule. Never raises: a failed fetch is a reading with move_pct=None."""
    fetch = fetch or yahoo_window_change
    readings: list[AnchorReading] = []
    for rule in rules:
        try:
            move = fetch(rule.symbol, start, end)
        except Exception as exc:  # network, HTTP, JSON: the anchor is advisory and must never break a run
            log.warning("market anchor: %s unavailable (%s)", rule.symbol, exc)
            readings.append(AnchorReading(rule.group, rule.symbol, None, 0, f"unavailable: {type(exc).__name__}"))
            continue
        if move is None:
            readings.append(AnchorReading(rule.group, rule.symbol, None, 0, "no price in window"))
            continue
        implied = 0
        if abs(move) >= rule.min_move_pct:
            went_up = move > 0
            implied = -1 if went_up == (rule.bearish_when == "up") else 1
        readings.append(AnchorReading(rule.group, rule.symbol, round(move, 3), implied,
                                      "" if implied else f"move under {rule.min_move_pct}%"))
    return readings


def implied_directions(readings: list[AnchorReading]) -> dict[str, int]:
    return {r.group: r.implied for r in readings if r.implied}


# The prompt's intensity anchors (expected NIFTY move from this item alone -> intensity), interpolated linearly.
INTENSITY_ANCHORS = ((0.0, 0.0), (0.1, 0.1), (0.25, 0.3), (0.5, 0.5), (1.0, 0.8), (2.0, 1.0))
PRICE_STATUS = "price_move"  # the scored price entry
EXPLAINED_STATUS = "price_explained"  # a market-move headline whose move is scored through the price entry instead


def intensity_for_nifty_move(nifty_pct: float) -> float:
    x = abs(nifty_pct)
    for (x0, y0), (x1, y1) in zip(INTENSITY_ANCHORS, INTENSITY_ANCHORS[1:]):
        if x <= x1:
            return round(y0 + (y1 - y0) * (x - x0) / (x1 - x0), 4)
    return INTENSITY_ANCHORS[-1][1]


def _explainer(judgements: list[ImpactJudgement], direction: int, articles: dict[str, Article]) -> Article | None:
    """The market-move headline that best explains the move: agreeing direction first, then relation confidence."""
    if not judgements:
        return None
    best = max(judgements, key=lambda j: (j.details.get("direction_llm", j.direction) == direction,
                                          float(j.details.get("relation_confidence") or 0), j.confidence))
    return articles.get(best.article_id)


def apply_price_moves(
    judgements: list[ImpactJudgement],
    articles: dict[str, Article],
    readings: list[AnchorReading],
    rules: tuple[AnchorRule, ...] | list[AnchorRule],
    seeds: dict,
    window: tuple[datetime, datetime],
    *,
    min_nifty_pct: float = 0.1,
    confidence: float = 0.8,
) -> tuple[list[ImpactJudgement], dict[str, Article]]:
    """Return (judgements with price entries added and replaced headlines zeroed, synthetic articles for the entries)."""
    by_group = {r.group: r for r in readings}
    out = list(judgements)
    synthetic: dict[str, Article] = {}
    for rule in rules:
        reading = by_group.get(rule.group)
        if not rule.seed or not rule.nifty_beta or reading is None or reading.move_pct is None:
            continue  # no price -> the headlines keep their LLM scores
        move = reading.move_pct
        sign = -1 if (move > 0) == (rule.bearish_when == "up") else 1
        nifty_pct = rule.nifty_beta * abs(move)
        direction = sign if move and nifty_pct >= min_nifty_pct else 0
        intensity = intensity_for_nifty_move(nifty_pct) if direction else 0.0
        explained = [j for j in out if j.seed_id == rule.seed and j.details.get("event_status") == "market_move"]
        explainer = _explainer(explained, direction, articles)
        name = rule.label or rule.symbol
        note = (f"{name} ({rule.symbol}) {move:+.2f}% over the window x beta {rule.nifty_beta:g} -> NIFTY "
                f"{sign * nifty_pct:+.2f}% -> intensity {intensity:.2f}"
                + ("" if direction else f" (under the {min_nifty_pct:g}% NIFTY floor: no signal)"))
        explained_ids = {j.article_id for j in explained}
        out = [replace(j, direction=0, intensity=0.0, confidence=0.0,
                       rationale=f"[{j.rationale.split('] ', 1)[0].lstrip('[')}] price: scored through the {name} move - {note}",
                       details={**j.details, "status": EXPLAINED_STATUS, "direction_llm": j.direction,
                                "intensity_llm": j.intensity, "price_symbol": rule.symbol})
               if j.article_id in explained_ids and j.seed_id == rule.seed else j for j in out]
        seed = seeds.get(rule.seed)
        aid = f"price:{rule.group}"
        start, end = window
        synthetic[aid] = Article(
            aid, "Yahoo Finance (price)", f"https://finance.yahoo.com/quote/{rule.symbol}",
            f"{name} {move:+.2f}% ({start:%d %b %H:%M} - {end:%d %b %H:%M} IST)", "", end, end, "global", "price")
        out.append(ImpactJudgement(
            article_id=aid, seed_id=rule.seed, family=seed.family if seed else "", direction=direction,
            confidence=confidence if direction else 0.0, intensity=intensity,
            rationale=f"[price] {note}" + (f"; explained by: {explainer.title}" if explainer else "; no headline found for this move"),
            model_name="price", shock_group=rule.group, cluster_id=aid,
            details={"status": PRICE_STATUS, "event_status": "market_move", "provenance": "market_data", "price_symbol": rule.symbol,
                     "move_pct": move, "nifty_beta": rule.nifty_beta, "nifty_pct": round(sign * nifty_pct, 4),
                     "evidence": explainer.title if explainer else "", "explained_by_url": explainer.url if explainer else "",
                     "explained_count": len(explained), "relation_confidence": 1.0, "surprise": "not_applicable"},
        ))
    return out, synthetic
