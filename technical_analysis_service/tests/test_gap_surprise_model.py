from datetime import date, timedelta

import numpy as np
import pandas as pd

from technical_analysis_service.research.gap_surprise.model import ModelSpec, fit_ridge, walk_forward

SPEC = ModelSpec("T", ("x1", "x2"), train_days=30, exclude_column="roll")


def _daily(n=300, seed=1):
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    return pd.DataFrame({
        "trade_date": [date(2024, 1, 1) + timedelta(days=i) for i in range(n)],
        "x1": x1, "x2": x2,
        "actual_gap": 0.002 * x1 - 0.001 * x2 + rng.normal(scale=0.0005, size=n),
        "exclude_from_tests": False,
        "roll": [i % 20 == 0 for i in range(n)],
    })


def test_ridge_recovers_linear_relation():
    d = _daily(400)
    mean, std, beta, intercept = fit_ridge(d[["x1", "x2"]].to_numpy(), d["actual_gap"].to_numpy(), alpha=1e-9)
    assert np.allclose(beta / std, [0.002, -0.001], atol=2e-4)


def test_day_t_outputs_ignore_day_t_target_and_all_later_data():
    t = 201                                                  # not a roll day (those are every 20th)
    base, _ = walk_forward(_daily(), SPEC)
    assert not np.isnan(base.at[t, "z_t"])
    d = _daily()
    d.loc[t + 1:, ["x1", "x2", "actual_gap"]] *= 7.0       # later data
    d.loc[t, "actual_gap"] += 0.05                           # today's own outcome
    changed, _ = walk_forward(d, SPEC)
    assert np.isclose(base.at[t, "expected_gap_t"], changed.at[t, "expected_gap_t"])
    # z(T) uses today's surprise over the std of earlier surprises: the denominator is unchanged
    ratio = changed.at[t, "z_t"] / changed.at[t, "surprise_t"]
    assert np.isclose(ratio, base.at[t, "z_t"] / base.at[t, "surprise_t"])
    assert base.loc[:t - 1].equals(changed.loc[:t - 1])


def test_excluded_roll_days_get_no_prediction_and_are_not_trained_on():
    out, coefs = walk_forward(_daily(), SPEC)
    d = _daily()
    assert out.loc[d["roll"], "expected_gap_t"].isna().all()
    assert len(coefs) == out["expected_gap_t"].notna().sum()
