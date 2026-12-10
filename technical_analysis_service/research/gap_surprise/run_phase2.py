"""Phase 2: fit the walk-forward expected-gap models and write diagnostics.

Reads output/research/gap_surprise/phase1/gap_daily_processed.csv (run Phase 1 first).
Diagnostics cover 2023-2025 only; the 2026 holdout is not evaluated here.

    python -m technical_analysis_service.research.gap_surprise.run_phase2
"""
from __future__ import annotations

from technical_analysis_service.runtime import SERVICE_ROOT

import numpy as np
import pandas as pd

from technical_analysis_service.research.gap_surprise.model import (
    MODEL_A, MODEL_B, RIDGE_ALPHA, Z_DAYS, coefficient_stability, diagnostics, passes_clear_beat, walk_forward,
)
from technical_analysis_service.research.gap_surprise.quality import _md

BASE = SERVICE_ROOT / "output" / "research" / "gap_surprise"
PHASE1_TABLE = BASE / "phase1" / "gap_daily_processed.csv"
OUTPUT_DIR = BASE / "phase2"
DIAG_YEARS = {"A": (2023, 2024, 2025), "B": (2024, 2025)}


def load_phase1() -> pd.DataFrame:
    daily = pd.read_csv(PHASE1_TABLE)
    daily["trade_date"] = pd.to_datetime(daily["trade_date"]).dt.date
    for col in ("exclude_from_tests", "gift_roll_day"):
        daily[col] = daily[col].astype(str).str.lower().eq("true")
    return daily


def _first(outputs: pd.DataFrame, col: str):
    s = outputs.dropna(subset=[col])["trade_date"]
    return s.iloc[0] if len(s) else None


def main() -> None:
    daily = load_phase1()
    results = {}
    for spec in (MODEL_A, MODEL_B):
        out, coefs = walk_forward(daily, spec)
        diag = diagnostics(daily, out, spec, DIAG_YEARS[spec.name])
        results[spec.name] = (spec, out, coefs, diag)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    merged = daily[["trade_date", "actual_gap", "exclude_from_tests", "gift_roll_day", "closing_regime"]].copy()
    for spec, out, coefs, diag in results.values():
        merged = merged.merge(out, on="trade_date", how="left")
        coefs.to_csv(OUTPUT_DIR / f"coefficients_model_{spec.name.lower()}.csv", index=False)
        diag.to_csv(OUTPUT_DIR / f"diagnostics_model_{spec.name.lower()}.csv")
    merged.to_csv(OUTPUT_DIR / "model_outputs.csv", index=False)

    L = ["# Phase 2: expected-gap models\n"]
    L.append(f"Walk-forward ridge (alpha={RIDGE_ALPHA} on window-standardised inputs, fixed in advance). "
             f"z-score = surprise / std of the previous {Z_DAYS} out-of-sample surprises. "
             "Diagnostics use 2023-2025 only; 2026 is the holdout and is not evaluated here.\n")
    L.append("Pre-stated rule for 'clearly beats the zero-gap baseline': lower RMSE in 2024 and in 2025, "
             "and the 95% bootstrap CI of the mean squared-error reduction over 2024-2025 above zero.\n")
    for spec, out, coefs, diag in results.values():
        p = spec.name.lower()
        ok, why = passes_clear_beat(diag)
        L.append(f"## Model {spec.name}: {', '.join(spec.inputs)}\n")
        L.append(f"- Training window: previous {spec.train_days} usable sessions"
                 + (f"; `{spec.exclude_column}` days excluded" if spec.exclude_column else "") + ".")
        L.append(f"- First expected gap: {_first(out, f'expected_gap_{p}')}; first z-score: {_first(out, f'z_{p}')}.")
        L.append(f"- **Clear beat vs zero: {'PASS' if ok else 'FAIL'}** ({why}).\n")
        shown = diag.copy()
        pct_cols = [c for c in shown.columns if c.endswith("_pct")]
        shown[pct_cols] = shown[pct_cols].round(3)
        for c in ("oos_r2", "corr_expected_actual", "direction_acc_all", "direction_acc_gap_ge_0.3pct"):
            shown[c] = shown[c].round(3)
        shown["mse_gain_ci"] = [f"[{lo * 1e6:.2f}, {hi * 1e6:.2f}]" for lo, hi in
                                zip(shown.pop("mse_gain_ci_low"), shown.pop("mse_gain_ci_high"))]
        L.append(_md(shown) + "\n")
        L.append("`mse_gain_ci`: 95% bootstrap CI of the mean squared-error reduction vs the zero-gap baseline, "
                 "gap measured as a fraction, shown x 1e6. Above zero = the model is better.\n")
        L.append("Coefficient stability (standardised betas, mean and std by year):\n")
        L.append(_md(coefficient_stability(coefs, DIAG_YEARS[spec.name]).round(5)) + "\n")
        z = out[f"z_{p}"]
        dev = out[[t.year in (2024, 2025) for t in out["trade_date"]]][f"z_{p}"].dropna()
        L.append(f"z-score check, 2024-2025: n={len(dev)}, std={dev.std():.2f}, "
                 f"|z|>=1.0: {int((dev.abs() >= 1).sum())}, >=1.5: {int((dev.abs() >= 1.5).sum())}, "
                 f">=2.0: {int((dev.abs() >= 2).sum())}.\n")
    (OUTPUT_DIR / "phase2_report.md").write_text("\n".join(L), encoding="utf-8")
    print(f"-> {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
