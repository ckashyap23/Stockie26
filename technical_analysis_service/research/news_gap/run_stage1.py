"""Stage 1 runner: news score vs opening gap.

    python -m technical_analysis_service.research.news_gap.run_stage1
"""
from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT, load_environment

load_environment()

from technical_analysis_service.research.gap_surprise.data import load_raw_inputs  # noqa: E402
from technical_analysis_service.research.gap_surprise.model import MODEL_A, MODEL_B, walk_forward  # noqa: E402
from technical_analysis_service.research.gap_surprise.processed import build_daily_table  # noqa: E402
from technical_analysis_service.research.gap_surprise.quality import _md  # noqa: E402
from technical_analysis_service.research.news_gap.stage1 import (  # noqa: E402
    STUDY_END, build_study_frame, load_news_scores, stage1_tables, verdicts,
)

OUTPUT_DIR = SERVICE_ROOT / "output" / "research" / "news_gap" / "stage1"


def main() -> None:
    raw = load_raw_inputs()
    daily = build_daily_table(raw, end=STUDY_END)
    models = None
    for spec in (MODEL_A, MODEL_B):
        out, _ = walk_forward(daily, spec)
        models = out if models is None else models.merge(out, on="trade_date")
    news = load_news_scores()
    d = build_study_frame(daily, models, news)
    tables = stage1_tables(d)
    verdict = verdicts(tables, d)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cols = ["trade_date", "news_score", "news_direction", "news_confidence", "news_call", "scored_before_open",
            "actual_gap", "gift_ret", "expected_gap_a", "surprise_a", "expected_gap_b", "surprise_b",
            "prev_intraday_ret", "prev_close_ret", "gift_roll_day", "closing_regime"]
    d[cols].to_csv(OUTPUT_DIR / "news_vs_gap_days.csv", index=False)

    calls = d[d["news_call"] != 0]
    L = ["# News score vs opening gap: Stage 1\n"]
    L.append(f"Sessions with a news score: {len(d)} ({d['trade_date'].min()} to {d['trade_date'].max()}); "
             f"directional calls: {len(calls)} (positive {int((calls['news_call'] > 0).sum())}, "
             f"negative {int((calls['news_call'] < 0).sum())}); neutral: {len(d) - len(calls)}. "
             f"Scored before the 09:15 open (true live): {int(d['scored_before_open'].sum())}; "
             "the rest are backfill or re-scores built from the previous calendar day's headlines.\n")
    L.append("**Pre-stated rules.** Precision established: hit rate 95% Wilson lower bound above 50%. "
             "Adds information: Spearman with the Model A or B surprise has a CI excluding zero.\n")
    L.append(f"- **Precision established: {verdict['precision_established']}**")
    L.append(f"- **Adds information beyond global cues / GIFT: {verdict['adds_information']}**\n")
    L.append("## 1. Direction precision on the news-call days (same days for every signal)\n")
    L.append(_md(tables["precision"]) + "\n")
    L.append("## 2. News precision by strength\n")
    L.append(_md(tables["by_strength"]) + "\n")
    L.append("## 3. Rank correlation of the news score with...\n")
    L.append(_md(tables["correlations"]) + "\n")
    L.append("## 4. Does news add to the forecast? gap = a + b*forecast + c*news\n")
    L.append(_md(tables["incremental"]) + "\n")
    L.append("Caveats: about 60 days, so only large effects are detectable; all days are in the gap study's "
             "2026 holdout; backfilled scores use the previous calendar day's headlines (no time of day), "
             "so they include news already priced into the previous close and miss early-morning news; "
             "prompt versions changed during the period.\n")
    (OUTPUT_DIR / "stage1_report.md").write_text("\n".join(L), encoding="utf-8")
    print(f"{len(d)} days -> {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
