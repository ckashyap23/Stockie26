"""Stage 1: news-score precision against the NIFTY opening gap.

Pre-stated rules (fixed before results):
  - "Precision established": on days with a directional news call, the share where the gap has
    the same sign has a 95% Wilson lower bound above 50%.
  - "Adds information": the Spearman correlation between the news score and the Model A or
    Model B surprise (actual gap minus forecast) has a 95% bootstrap CI excluding zero.
Everything here is indicative: ~60 days, all inside the gap study's 2026 holdout.
"""
from __future__ import annotations

from datetime import date, datetime, time

import numpy as np
import pandas as pd

from technical_analysis_service.common.config import get_settings
from technical_analysis_service.data_manager.db.client_factory import get_database_client
from technical_analysis_service.research.gap_surprise import config as gcfg

STUDY_START = date(2026, 9, 1)      # first backfilled news date is 2026-09-09
STUDY_END = date(2026, 12, 10)
BIG_GAP = 0.003
BOOTSTRAP_N = 2000
SEED = 11


def load_news_scores() -> pd.DataFrame:
    db = get_database_client(get_settings())
    db.connect()
    try:
        cur = db.conn.cursor()
        cur.execute('''SELECT next_trade_date, news_score, news_direction, news_confidence, news_run_id, news_scored_at
                       FROM "NiftyPrediction" WHERE symbol = 'NIFTY' AND news_score IS NOT NULL ORDER BY 1''')
        rows = cur.fetchall()
    finally:
        db.close()
    news = pd.DataFrame(rows, columns=["trade_date", "news_score", "news_direction", "news_confidence",
                                       "news_run_id", "news_scored_at"])
    news["news_score"] = news["news_score"].astype(float)
    news["news_confidence"] = news["news_confidence"].astype(float)
    open_ist = [datetime.combine(d, time(9, 15), tzinfo=gcfg.IST) for d in news["trade_date"]]
    news["scored_before_open"] = [s.astimezone(gcfg.IST) < o for s, o in zip(news["news_scored_at"], open_ist)]
    return news


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return np.nan, np.nan
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def spearman_ci(x: pd.Series, y: pd.Series) -> tuple[float, float, float, int]:
    d = pd.DataFrame({"x": x, "y": y}).dropna()
    if len(d) < 5:
        return np.nan, np.nan, np.nan, len(d)
    rho = d["x"].rank().corr(d["y"].rank())
    rng = np.random.default_rng(SEED)
    draws = []
    for _ in range(BOOTSTRAP_N):
        s = d.iloc[rng.integers(0, len(d), len(d))]
        draws.append(s["x"].rank().corr(s["y"].rank()))
    lo, hi = np.nanquantile(draws, [0.025, 0.975])
    return rho, lo, hi, len(d)


def precision_row(name: str, signal: pd.Series, gap: pd.Series) -> dict:
    d = pd.DataFrame({"s": np.sign(signal), "g": np.sign(gap), "abs_gap": gap.abs()}).dropna()
    d = d[d["s"] != 0]
    out = {"signal": name}
    for label, part in (("all", d), (f"gap>={BIG_GAP:.1%}", d[d["abs_gap"] >= BIG_GAP])):
        hits, n = int((part["s"] == part["g"]).sum()), len(part)
        lo, hi = wilson(hits, n)
        out.update({f"{label} n": n, f"{label} hit%": round(100 * hits / n, 1) if n else np.nan,
                    f"{label} 95% CI": f"[{100 * lo:.0f}, {100 * hi:.0f}]" if n else ""})
    return out


def incremental_beta(gap: pd.Series, forecast: pd.Series, score: pd.Series) -> tuple[float, float, float, int]:
    """OLS gap ~ forecast + score; bootstrap CI of the score coefficient (gap in %, per 1.0 of score)."""
    d = pd.DataFrame({"g": gap * 100, "f": forecast * 100, "s": score}).dropna()

    def beta(frame):
        x = np.column_stack([np.ones(len(frame)), frame["f"], frame["s"]])
        return np.linalg.lstsq(x, frame["g"].to_numpy(), rcond=None)[0][2]

    rng = np.random.default_rng(SEED)
    draws = [beta(d.iloc[rng.integers(0, len(d), len(d))]) for _ in range(BOOTSTRAP_N)]
    lo, hi = np.quantile(draws, [0.025, 0.975])
    return beta(d), lo, hi, len(d)


def build_study_frame(daily: pd.DataFrame, models: pd.DataFrame, news: pd.DataFrame) -> pd.DataFrame:
    d = daily.copy()
    d["prev_intraday_ret"] = (d["close"] / d["open"] - 1).shift(1)
    d["prev_close_ret"] = (d["close"] / d["close"].shift(1) - 1).shift(1)
    d = d.merge(models, on="trade_date", how="left").merge(news, on="trade_date", how="inner")
    d = d[(d["trade_date"] >= STUDY_START) & (d["trade_date"] <= STUDY_END) & ~d["exclude_from_tests"]]
    d["news_call"] = np.where(d["news_direction"].eq("neutral"), 0, np.sign(d["news_score"]))
    return d.reset_index(drop=True)


def stage1_tables(d: pd.DataFrame) -> dict[str, pd.DataFrame]:
    calls = d[d["news_call"] != 0]
    gap = calls["actual_gap"]
    precision = pd.DataFrame([
        precision_row("News score", calls["news_call"], gap),
        precision_row("GIFT 15:30->08:55 move", calls["gift_ret"], gap),
        precision_row("Model A forecast (global cues)", calls["expected_gap_a"], gap),
        precision_row("Model B forecast (GIFT)", calls["expected_gap_b"], gap),
        precision_row("Previous day's move (momentum)", calls["prev_close_ret"], gap),
        precision_row("Always 'gap down' (base rate)", pd.Series(-1.0, index=calls.index), gap),
        precision_row("News: negative calls only", calls["news_call"].where(calls["news_call"] < 0), gap),
        precision_row("News: positive calls only", calls["news_call"].where(calls["news_call"] > 0), gap),
        precision_row("News: scored before the open (live)",
                      calls["news_call"].where(calls["scored_before_open"]), gap),
    ]).set_index("signal")

    split = []
    for col, label in (("news_confidence", "confidence"), ("abs_score", "|score|")):
        c = calls.assign(abs_score=calls["news_score"].abs())
        median = c[col].median()
        for name, part in ((f"{label} above median ({median:.2f})", c[c[col] > median]),
                           (f"{label} at/below median", c[c[col] <= median])):
            split.append(precision_row(name, part["news_call"], part["actual_gap"]))
    by_strength = pd.DataFrame(split).set_index("signal")

    corr_rows = []
    for label, y in (("opening gap", d["actual_gap"]),
                     ("Model A surprise (gap - global-cue forecast)", d["surprise_a"]),
                     ("Model B surprise (gap - GIFT forecast)", d["surprise_b"]),
                     ("previous day's intraday move (stale news check)", d["prev_intraday_ret"]),
                     ("previous day's close-to-close move", d["prev_close_ret"])):
        rho, lo, hi, n = spearman_ci(d["news_score"], y)
        corr_rows.append({"news score vs": label, "n": n, "spearman": round(rho, 3),
                          "95% CI": f"[{lo:.2f}, {hi:.2f}]", "CI excludes 0": bool(lo > 0 or hi < 0)})
    correlations = pd.DataFrame(corr_rows).set_index("news score vs")

    inc_rows = []
    for label, f in (("Model A forecast", d["expected_gap_a"]), ("Model B forecast", d["expected_gap_b"])):
        b, lo, hi, n = incremental_beta(d["actual_gap"], f, d["news_score"])
        inc_rows.append({"gap ~ forecast + news": label, "n": n, "news coef (gap % per 1.0 score)": round(b, 3),
                         "95% CI": f"[{lo:.3f}, {hi:.3f}]", "CI excludes 0": bool(lo > 0 or hi < 0)})
    incremental = pd.DataFrame(inc_rows).set_index("gap ~ forecast + news")
    return {"precision": precision, "by_strength": by_strength, "correlations": correlations,
            "incremental": incremental}


def verdicts(tables: dict[str, pd.DataFrame], d: pd.DataFrame) -> dict[str, str]:
    calls = d[d["news_call"] != 0]
    hits = int((calls["news_call"] == np.sign(calls["actual_gap"])).sum())
    lo, _ = wilson(hits, len(calls))
    corr = tables["correlations"]
    adds = any(corr.loc[k, "CI excludes 0"] and corr.loc[k, "spearman"] > 0
               for k in corr.index if "surprise" in k)
    return {
        "precision_established": f"{'YES' if lo > 0.5 else 'NO'} (hit rate {hits}/{len(calls)}, "
                                 f"95% Wilson lower bound {lo:.1%} vs 50%)",
        "adds_information": f"{'YES' if adds else 'NO'} (Spearman with Model A/B surprise, CI must exclude 0)",
    }
