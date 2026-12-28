from __future__ import annotations


from .option_features import compute_option_features_for_chain
from .live_quotes import QuoteFetcher, refresh_contract_quotes
from .repository import apply_prev_session_liquidity, load_option_chain_with_calcs, load_prev_session_liquidity
from .risk import calculate_strategy_risk
from .schema import OptionBias, OptionSelectionResult, OptionStrategyCandidate
from .scoring import score_option_candidate
from .strategy_builder import build_strategy_candidates
from .strategy_rules import choose_option_strategy_type
from .candidate_filter import PREFERRED_LONG_MAX_DTE
from technical_analysis_service.execution.cascade import DEFAULT_OPTION_DELTA
from technical_analysis_service.analysis.prediction.schema import UnderlyingView

MIN_UNDERLYING_SCORE = 65
MIN_CANDIDATE_SCORE = 65
PREFERRED_LONG_DTE = PREFERRED_LONG_MAX_DTE  # farthest expiry in the long window
PREFERRED_LONG_DELTA = 0.58


def select_option_strategy(
    db_client,
    underlying_view: UnderlyingView,
    spot_price: float,
    as_of_time: str | None = None,
    atm_iv_history_90d: list[float] | None = None,
    fetch_live_quotes: QuoteFetcher | None = None,
    diagnostics: dict | None = None,
    min_prev_session_volume: int | None = None,
) -> OptionSelectionResult:
    prediction_side = _prediction_side(underlying_view)
    if prediction_side == "NO_POSITION":
        return no_trade_result(underlying_view.symbol, underlying_view.trade_date, "Underlying signal is NO_POSITION")

    option_bias = _option_bias_from_prediction(prediction_side, underlying_view.strength_score)

    contracts = load_option_chain_with_calcs(db_client, underlying_view.symbol, as_of_time=as_of_time)
    if not contracts:
        return no_trade_result(underlying_view.symbol, underlying_view.trade_date, "No option chain rows available", option_bias)

    diag = diagnostics if diagnostics is not None else {}
    execution_date = str(as_of_time)[:10] if as_of_time else str(underlying_view.trade_date)[:10]
    try:
        session_date, session_stats = load_prev_session_liquidity(db_client, underlying_view.symbol, execution_date)
    except Exception as exc:  # noqa: BLE001 - liquidity falls back to "volume not judged"
        print(f"WARN previous-session option volume unavailable: {exc}")
        session_date, session_stats = None, {}
    contracts = apply_prev_session_liquidity(contracts, session_date, session_stats)
    diag["liquidity_session"] = session_date
    if fetch_live_quotes is not None:
        contracts, refreshed = refresh_contract_quotes(contracts, fetch_live_quotes, spot_price, execution_date)
        diag["live_quotes_refreshed"] = refreshed

    features = compute_option_features_for_chain(contracts, spot_price, underlying_view.trade_date, atm_iv_history_90d)
    if min_prev_session_volume is not None:
        features = _apply_min_prev_session_volume(contracts, features, min_prev_session_volume)
    atm_iv_rank = _atm_metric(features, spot_price, metric="iv_rank_90d")
    atm_iv_percentile = _atm_metric(features, spot_price, metric="iv_percentile_90d")
    min_dte = min((feature.days_to_expiry for feature in features.values()), default=None)
    strategy_type = choose_option_strategy_type(
        option_bias,
        atm_iv_rank,
        atm_iv_percentile,
        underlying_view.expected_move_pct,
        underlying_view.expected_holding_days,
        min_dte,
    )
    if strategy_type == "NO_TRADE":
        return no_trade_result(underlying_view.symbol, underlying_view.trade_date, "Strategy rules returned NO_TRADE", option_bias)

    candidates = build_strategy_candidates(strategy_type, contracts, features, underlying_view, spot_price)
    if not candidates:
        return no_trade_result(underlying_view.symbol, underlying_view.trade_date, "No candidates passed base filters", option_bias)

    scored = [
        score_option_candidate(calculate_strategy_risk(candidate), underlying_view, features)
        for candidate in candidates
    ]
    scored.sort(key=_candidate_rank)
    best = scored[0]
    return OptionSelectionResult(
        underlying=underlying_view.symbol,
        trade_date=underlying_view.trade_date,
        selected_strategy=best,
        option_bias=option_bias,
        no_trade_reason=None,
        evaluated_candidate_count=len(scored),
    )


def _apply_min_prev_session_volume(contracts, features, min_volume: int):
    """Mark contracts that traded fewer than min_volume units the previous session as not tradeable.

    With no previous session stored (liquidity_basis "unavailable") the rule cannot be
    judged and nothing is marked, so the variant falls back to the production choice.
    """
    from dataclasses import replace

    out = dict(features)
    for contract in contracts:
        if contract.liquidity_basis == "unavailable":
            continue
        if (contract.volume or 0) >= min_volume:
            continue
        feature = out.get(contract.tradingsymbol)
        if feature is None:
            continue
        out[contract.tradingsymbol] = replace(
            feature,
            is_tradeable=False,
            rejection_reasons=[*feature.rejection_reasons, f"previous-session volume below {min_volume:,}"],
        )
    return out


def no_trade_result(
    underlying: str,
    trade_date: str,
    reason: str,
    option_bias: OptionBias = "NEUTRAL",
    evaluated_candidate_count: int = 0,
) -> OptionSelectionResult:
    return OptionSelectionResult(
        underlying=underlying,
        trade_date=trade_date,
        selected_strategy=OptionStrategyCandidate(
            strategy_type="NO_TRADE",
            legs=[],
            direction="NEUTRAL",
            expected_underlying_move_pct=None,
            expected_underlying_move_abs=None,
            expected_holding_days=0,
            entry_debit_or_credit=None,
            max_profit=None,
            max_loss=None,
            breakeven=None,
            reward_risk=None,
            total_delta=None,
            total_gamma=None,
            total_theta=None,
            total_vega=None,
            score=0.0,
            confidence="LOW",
            reasons=[],
            warnings=[reason],
        ),
        option_bias=option_bias,
        no_trade_reason=reason,
        evaluated_candidate_count=evaluated_candidate_count,
    )


def _atm_metric(features: dict[str, object], spot_price: float, metric: str) -> float | None:
    option_features = list(features.values())
    if not option_features:
        return None
    atm = min(option_features, key=lambda feature: abs(feature.strike - spot_price))  # type: ignore[attr-defined]
    value = getattr(atm, metric, None)
    return float(value) if value is not None else None


def _prediction_side(underlying_view: UnderlyingView) -> str:
    direction = str(underlying_view.direction)
    if direction in {"CALL", "PUT", "NO_POSITION"}:
        return direction
    raw_signal = str(underlying_view.raw_signal)
    if raw_signal in {"CALL", "PUT"}:
        return raw_signal
    if direction == "BULLISH":
        return "CALL"
    if direction == "BEARISH":
        return "PUT"
    return "NO_POSITION"


def _option_bias_from_prediction(prediction_side: str, strength_score: float) -> OptionBias:
    if prediction_side == "CALL":
        return "BULLISH_STRONG" if strength_score >= 80 else "BULLISH_MODERATE"
    if prediction_side == "PUT":
        return "BEARISH_STRONG" if strength_score >= 80 else "BEARISH_MODERATE"
    return "NEUTRAL"


def _candidate_rank(candidate: OptionStrategyCandidate) -> tuple[float, float, float]:
    buy_leg = next((leg for leg in candidate.legs if leg.side == "BUY"), None)
    if buy_leg is None:
        return (float("inf"), float("inf"), -candidate.score)
    return (
        abs(buy_leg.features.days_to_expiry - PREFERRED_LONG_DTE),
        abs(
            abs(
                buy_leg.contract.delta
                if buy_leg.contract.delta is not None
                else DEFAULT_OPTION_DELTA
            )
            - PREFERRED_LONG_DELTA
        ),
        -candidate.score,
    )
