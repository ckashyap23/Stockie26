"""Option-filter variants paper-traded alongside the production selection.

A variant re-runs option selection with one extra rule and is stored under its own
model_version, so every existing report, dashboard and backtest (all filtered on
model_version) keeps seeing only the production trades. When the variant picks the
same contract as production, no second trade is placed: the production trade counts
for both. See scripts/daily_NIFTY/option_filter_variant_report.py for the comparison.
"""
from __future__ import annotations

MIN_PREV_SESSION_VOLUME = 50_000
VARIANT_SUFFIX = "_vol50k"


def variant_model_version(base_model_version: str) -> str:
    return f"{base_model_version}{VARIANT_SUFFIX}"
