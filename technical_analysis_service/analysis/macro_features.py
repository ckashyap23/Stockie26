"""Point-in-time macro feature engineering for NIFTY signal dates."""
from __future__ import annotations


import numpy as np
import pandas as pd


MACRO_FEATURE_COLUMNS = [
    "crude_ret_1d",
    "crude_ret_5d",
    "us10y_chg_1d",
    "us10y_chg_5d",
    "us10y_level",
    "usdinr_ret_1d",
    "usdinr_ret_5d",
    "fii_net_cr",
    "fii_net_1d_cr",
    "fii_net_5d_cr",
    "dii_net_cr",
    "fii_idx_long_ratio",
    "fii_idx_long_ratio_chg5",
    "crude_ret_5d_z",
    "us10y_chg_5d_z",
    "usdinr_ret_5d_z",
    "fii_net_5d_z",
    "fii_idx_5d_z",
    "crude_ret_5d_orth_z",
    "usdinr_ret_5d_orth_z",
    "macro_risk_off",
]

# macro_risk_off counts each shock once: the US 10Y yield z-score is the anchor; crude and USD/INR
# enter only through the part of their move the anchor (and, for USD/INR, crude) does not explain.
MACRO_WEIGHTS = {"us10y": 0.50, "crude": 0.25, "usdinr": 0.25}
ORTH_CLIP = 3.0


def _rolling_zscore(values: pd.Series, window: int) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    valid = numeric.dropna()
    mean = valid.rolling(window=window, min_periods=window).mean()
    std = valid.rolling(window=window, min_periods=window).std(ddof=0)
    return ((valid - mean) / std.replace(0, np.nan)).reindex(numeric.index)


def _shifted_rolling_robust_zscore(values: pd.Series, window: int) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    valid = numeric.dropna()
    history = valid.shift(1)
    median = history.rolling(window=window, min_periods=window).median()
    mad = history.rolling(window=window, min_periods=window).apply(
        lambda sample: np.median(np.abs(sample - np.median(sample))),
        raw=True,
    )
    zscore = (valid - median) / (1.4826 * mad.replace(0, np.nan))
    return zscore.clip(lower=-3.0, upper=3.0).reindex(numeric.index)


def _source_pct_change(values: pd.Series, periods: int) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    return numeric.dropna().pct_change(periods, fill_method=None).reindex(numeric.index)


def _source_diff(values: pd.Series, periods: int) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    return numeric.dropna().diff(periods).reindex(numeric.index)


def _source_rolling_sum(values: pd.Series, window: int) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    return (
        numeric.dropna()
        .rolling(window=window, min_periods=window)
        .sum()
        .reindex(numeric.index)
    )


def _orthogonal_z(target: pd.Series, regressors: list[pd.Series], window: int, min_periods: int) -> pd.Series:
    """Point-in-time residual z-score of ``target`` after removing what ``regressors`` explain.

    For each row t, an OLS of target on the regressors available at t is fitted on the previous
    ``window`` rows only (rows before t with target and those regressors present, at least
    ``min_periods`` of them). The residual at t is scaled by the fit's residual standard deviation and
    clipped to +/-ORTH_CLIP. With no regressor available at t, the result is NaN; when the regressors
    explain the target fully (no residual spread), it is 0: the input adds nothing new.
    """
    y = pd.to_numeric(target, errors="coerce").to_numpy(dtype=float)
    xs = [pd.to_numeric(r, errors="coerce").to_numpy(dtype=float) for r in regressors]
    out = np.full(len(y), np.nan)
    for t in range(len(y)):
        if np.isnan(y[t]):
            continue
        use = [x for x in xs if not np.isnan(x[t])]
        if not use:
            continue
        lo = max(0, t - window)
        hist_y = y[lo:t]
        hist_x = np.column_stack([x[lo:t] for x in use]) if t > lo else np.empty((0, len(use)))
        ok = ~np.isnan(hist_y) & ~np.isnan(hist_x).any(axis=1)
        n, k = int(ok.sum()), len(use) + 1
        if n < max(min_periods, k + 2):
            continue
        design = np.column_stack([np.ones(n), hist_x[ok]])
        beta, *_ = np.linalg.lstsq(design, hist_y[ok], rcond=None)
        resid = hist_y[ok] - design @ beta
        scale = np.sqrt((resid ** 2).sum() / (n - k))
        spread = np.std(hist_y[ok])
        if not spread > 0:
            continue
        if scale <= 1e-9 * spread:
            out[t] = 0.0    # the regressors explain the target fully: no new information
            continue
        current = np.concatenate([[1.0], [x[t] for x in use]])
        out[t] = np.clip((y[t] - current @ beta) / scale, -ORTH_CLIP, ORTH_CLIP)
    return pd.Series(out, index=target.index)


def calculate_macro_features(raw: pd.DataFrame, trailing_window: int) -> pd.DataFrame:
    if trailing_window < 2:
        raise ValueError("trailing_window must be >= 2")
    if raw.empty:
        return pd.DataFrame(columns=["signal_date", *MACRO_FEATURE_COLUMNS])

    required = {
        "factor_date",
        "crude_close",
        "us10y_level",
        "usdinr_close",
        "fii_net_cr",
        "dii_net_cr",
        "fii_idx_fut_long",
        "fii_idx_fut_short",
    }
    missing = sorted(required - set(raw.columns))
    if missing:
        raise ValueError(f"Missing macro input columns: {', '.join(missing)}")

    frame = raw.copy()
    frame["signal_date"] = pd.to_datetime(frame["factor_date"], errors="coerce")
    frame = frame.dropna(subset=["signal_date"]).sort_values("signal_date").reset_index(drop=True)

    crude = pd.to_numeric(frame["crude_close"], errors="coerce")
    us10y = pd.to_numeric(frame["us10y_level"], errors="coerce")
    usdinr = pd.to_numeric(frame["usdinr_close"], errors="coerce")
    fii = pd.to_numeric(frame["fii_net_cr"], errors="coerce")

    frame["crude_ret_1d"] = _source_pct_change(crude, 1)
    frame["crude_ret_5d"] = _source_pct_change(crude, 5)
    frame["us10y_chg_1d"] = _source_diff(us10y, 1) * 100.0
    frame["us10y_chg_5d"] = _source_diff(us10y, 5) * 100.0
    frame["usdinr_ret_1d"] = _source_pct_change(usdinr, 1)
    frame["usdinr_ret_5d"] = _source_pct_change(usdinr, 5)
    frame["fii_net_cr"] = fii
    frame["fii_net_1d_cr"] = fii
    frame["fii_net_5d_cr"] = _source_rolling_sum(fii, 5)
    frame["dii_net_cr"] = pd.to_numeric(frame["dii_net_cr"], errors="coerce")
    fii_idx_long = pd.to_numeric(frame["fii_idx_fut_long"], errors="coerce")
    fii_idx_short = pd.to_numeric(frame["fii_idx_fut_short"], errors="coerce")
    fii_idx_total = fii_idx_long + fii_idx_short
    frame["fii_idx_long_ratio"] = (fii_idx_long / fii_idx_total).where(
        fii_idx_total > 0
    )
    frame["fii_idx_long_ratio_chg5"] = _source_diff(
        frame["fii_idx_long_ratio"], 5
    )

    components = {
        "crude_ret_5d_z": _shifted_rolling_robust_zscore(
            frame["crude_ret_5d"],
            trailing_window,
        ),
        "us10y_chg_5d_z": _rolling_zscore(frame["us10y_chg_5d"], trailing_window),
        "usdinr_ret_5d_z": _shifted_rolling_robust_zscore(
            frame["usdinr_ret_5d"],
            trailing_window,
        ),
        "fii_net_5d_z": _rolling_zscore(frame["fii_net_5d_cr"], trailing_window),
        "fii_idx_5d_z": -_shifted_rolling_robust_zscore(
            frame["fii_idx_long_ratio_chg5"],
            trailing_window,
        ),
    }
    for column, values in components.items():
        frame[column] = values

    # Overlap is estimated on twice the z-score window (default 120 sessions) for stabler fits.
    orth_window = 2 * trailing_window
    frame["crude_ret_5d_orth_z"] = _orthogonal_z(
        frame["crude_ret_5d_z"], [frame["us10y_chg_5d_z"]], orth_window, trailing_window,
    )
    frame["usdinr_ret_5d_orth_z"] = _orthogonal_z(
        frame["usdinr_ret_5d_z"], [frame["us10y_chg_5d_z"], frame["crude_ret_5d_z"]],
        orth_window, trailing_window,
    )
    parts = {
        "us10y": frame["us10y_chg_5d_z"],
        "crude": frame["crude_ret_5d_orth_z"],
        "usdinr": frame["usdinr_ret_5d_orth_z"],
    }
    weighted = pd.DataFrame({k: v * MACRO_WEIGHTS[k] for k, v in parts.items()}, index=frame.index)
    available_weights = pd.DataFrame({k: v.notna() * MACRO_WEIGHTS[k] for k, v in parts.items()}, index=frame.index)
    weight_sum = available_weights.sum(axis=1)
    frame["macro_risk_off"] = weighted.sum(axis=1, skipna=True) / weight_sum
    frame.loc[weight_sum == 0, "macro_risk_off"] = np.nan

    frame["signal_date"] = frame["signal_date"].dt.date
    return frame[["signal_date", *MACRO_FEATURE_COLUMNS]]
