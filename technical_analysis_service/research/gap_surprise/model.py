"""Phase 2: walk-forward expected-gap models (spec section 4).

Model A: global cues without GIFT (main test). Model B: GIFT 15:30 -> 08:55 move only.
For each date D the model is fitted on the previous `train_days` usable sessions only (inputs
standardised with that window only), so D's expected gap never sees D or later data.
Surprise z-score = surprise / std of the previous `z_days` out-of-sample surprises (excluding D).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

RIDGE_ALPHA = 1.0          # fixed in advance, standardised inputs; not tuned
Z_DAYS = 120


@dataclass(frozen=True)
class ModelSpec:
    name: str
    inputs: tuple[str, ...]
    train_days: int
    exclude_column: str | None = None   # rows where this is True are neither fitted nor predicted


MODEL_A = ModelSpec("A", ("sp500_ret", "asia_avg_ret", "brent_chg", "usdinr_chg", "us_vix_chg"), 250)
MODEL_B = ModelSpec("B", ("gift_ret",), 120, exclude_column="gift_roll_day")


def fit_ridge(x: np.ndarray, y: np.ndarray, alpha: float = RIDGE_ALPHA):
    """Ridge on window-standardised inputs with an unpenalised intercept."""
    mean, std = x.mean(axis=0), x.std(axis=0, ddof=0)
    std = np.where(std > 0, std, 1.0)
    z = (x - mean) / std
    y_mean = y.mean()
    beta = np.linalg.solve(z.T @ z + alpha * np.eye(z.shape[1]), z.T @ (y - y_mean))
    return mean, std, beta, y_mean


def usable_rows(daily: pd.DataFrame, spec: ModelSpec) -> pd.Series:
    ok = ~daily["exclude_from_tests"].astype(bool) & daily["actual_gap"].notna()
    ok &= daily[list(spec.inputs)].notna().all(axis=1)
    if spec.exclude_column:
        ok &= ~daily[spec.exclude_column].astype(bool)
    return ok


def walk_forward(daily: pd.DataFrame, spec: ModelSpec) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return per-date outputs (expected, surprise, z) and per-date coefficients."""
    daily = daily.sort_values("trade_date").reset_index(drop=True)
    usable = usable_rows(daily, spec).to_numpy()
    x_all = daily[list(spec.inputs)].to_numpy(dtype=float)
    y_all = daily["actual_gap"].to_numpy(dtype=float)
    p = spec.name.lower()

    expected = np.full(len(daily), np.nan)
    coefs = []
    history: list[int] = []                  # indices of usable rows before the current date
    for i in range(len(daily)):
        if len(history) >= spec.train_days and usable[i]:
            idx = history[-spec.train_days:]
            mean, std, beta, intercept = fit_ridge(x_all[idx], y_all[idx])
            expected[i] = intercept + ((x_all[i] - mean) / std) @ beta
            coefs.append({"trade_date": daily.at[i, "trade_date"], "intercept": intercept,
                          **{f"beta_{c}": b for c, b in zip(spec.inputs, beta)},
                          "train_start": daily.at[idx[0], "trade_date"], "train_end": daily.at[idx[-1], "trade_date"]})
        if usable[i]:
            history.append(i)

    surprise = y_all - expected
    z = np.full(len(daily), np.nan)
    past: list[float] = []
    for i in range(len(daily)):
        if not np.isnan(surprise[i]):
            if len(past) >= Z_DAYS:
                sd = np.std(past[-Z_DAYS:], ddof=1)
                z[i] = surprise[i] / sd if sd > 0 else np.nan
            past.append(surprise[i])

    out = pd.DataFrame({
        "trade_date": daily["trade_date"],
        f"expected_gap_{p}": expected,
        f"surprise_{p}": surprise,
        f"z_{p}": z,
    })
    return out, pd.DataFrame(coefs)


def _bootstrap_mse_gain(err_model: np.ndarray, err_zero: np.ndarray, n: int = 2000, seed: int = 7):
    rng = np.random.default_rng(seed)
    gain = err_zero ** 2 - err_model ** 2
    draws = [gain[rng.integers(0, len(gain), len(gain))].mean() for _ in range(n)]
    return float(np.quantile(draws, 0.025)), float(np.quantile(draws, 0.975))


def diagnostics(daily: pd.DataFrame, outputs: pd.DataFrame, spec: ModelSpec, years: tuple[int, ...]) -> pd.DataFrame:
    p = spec.name.lower()
    d = daily[["trade_date", "actual_gap"]].merge(outputs, on="trade_date")
    d = d.dropna(subset=[f"expected_gap_{p}"])
    d["year"] = [t.year for t in d["trade_date"]]
    rows = []
    groups = [(str(y), d[d["year"] == y]) for y in years] + [("2024-2025", d[d["year"].isin([2024, 2025])])]
    for label, g in groups:
        if g.empty:
            continue
        actual, exp = g["actual_gap"].to_numpy(), g[f"expected_gap_{p}"].to_numpy()
        err = actual - exp
        big = np.abs(actual) >= 0.003
        lo, hi = _bootstrap_mse_gain(err, actual)
        rows.append({
            "period": label, "days": len(g),
            "rmse_model_pct": np.sqrt(np.mean(err ** 2)) * 100,
            "rmse_zero_pct": np.sqrt(np.mean(actual ** 2)) * 100,
            "rmse_reduction_pct": (1 - np.sqrt(np.mean(err ** 2)) / np.sqrt(np.mean(actual ** 2))) * 100,
            "mae_model_pct": np.mean(np.abs(err)) * 100,
            "oos_r2": 1 - np.sum(err ** 2) / np.sum(actual ** 2),
            "corr_expected_actual": np.corrcoef(exp, actual)[0, 1],
            "direction_acc_all": np.mean(np.sign(exp) == np.sign(actual)),
            "direction_acc_gap_ge_0.3pct": np.mean(np.sign(exp[big]) == np.sign(actual[big])) if big.any() else np.nan,
            "mse_gain_ci_low": lo, "mse_gain_ci_high": hi,
        })
    return pd.DataFrame(rows).set_index("period")


def coefficient_stability(coefs: pd.DataFrame, years: tuple[int, ...]) -> pd.DataFrame:
    c = coefs.copy()
    c["year"] = [t.year for t in c["trade_date"]]
    c = c[c["year"].isin(years)]
    betas = [col for col in c.columns if col.startswith("beta_")]
    agg = c.groupby("year")[betas].agg(["mean", "std"])
    agg.columns = [f"{b.replace('beta_', '')} {s}" for b, s in agg.columns]
    return agg


def passes_clear_beat(diag: pd.DataFrame) -> tuple[bool, str]:
    """Pre-stated rule: lower RMSE than zero in 2024 and in 2025, and MSE-gain 95% CI above zero over 2024-2025."""
    needed = {"2024", "2025", "2024-2025"}
    if not needed.issubset(diag.index):
        return False, "missing development years"
    each_year = all(diag.loc[y, "rmse_model_pct"] < diag.loc[y, "rmse_zero_pct"] for y in ("2024", "2025"))
    ci = diag.loc["2024-2025", "mse_gain_ci_low"] > 0
    return each_year and ci, f"beats zero in 2024 and 2025: {each_year}; MSE-gain CI above zero: {ci}"
