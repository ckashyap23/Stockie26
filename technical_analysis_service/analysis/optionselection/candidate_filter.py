from __future__ import annotations


from technical_analysis_service.execution.cascade import DEFAULT_OPTION_DELTA

from .schema import OptionContract, OptionFeatures

# Long options: at most about two weeks out, where weekly NIFTY options still trade.
# The minimum is 7 so a weekly expiry is always in range (from a Wednesday the next
# two are 6 and 13 days out). The selector prefers the farthest one in range.
PREFERRED_LONG_MIN_DTE = 7
PREFERRED_LONG_MAX_DTE = 15
PREFERRED_SPREAD_MIN_DTE = 7
PREFERRED_SPREAD_MAX_DTE = 30
MAX_LONG_OPTION_SPREAD_PCT = 0.05
MIN_LIQUIDITY_SCORE = 60
MIN_SELL_LEG_LIQUIDITY_SCORE = 50
LONG_CALL_MIN_DELTA = 0.50
LONG_CALL_MAX_DELTA = 0.70
LONG_PUT_MIN_DELTA = -0.70
LONG_PUT_MAX_DELTA = -0.50
SPREAD_BUY_LEG_MIN_DELTA = 0.45
SPREAD_BUY_LEG_MAX_DELTA = 0.65
SPREAD_SELL_LEG_MIN_DELTA = 0.20
SPREAD_SELL_LEG_MAX_DELTA = 0.40
MAX_THETA_BURN_PCT_PER_DAY_HARD = 0.12


def filter_long_call_candidates(
    contracts: list[OptionContract],
    features: dict[str, OptionFeatures],
) -> list[OptionContract]:
    return [
        contract
        for contract in contracts
        if contract.option_type == "CE" and _long_candidate_ok(contract, features)
    ]


def filter_long_put_candidates(
    contracts: list[OptionContract],
    features: dict[str, OptionFeatures],
) -> list[OptionContract]:
    return [
        contract
        for contract in contracts
        if contract.option_type == "PE" and _long_candidate_ok(contract, features)
    ]


def filter_spread_buy_leg_candidates(
    contracts: list[OptionContract],
    features: dict[str, OptionFeatures],
    option_type: str,
) -> list[OptionContract]:
    output: list[OptionContract] = []
    for contract in contracts:
        f = features.get(contract.tradingsymbol)
        delta = abs(contract.delta) if contract.delta is not None else None
        if (
            contract.option_type == option_type
            and f is not None
            and f.is_tradeable
            and f.liquidity_score >= MIN_LIQUIDITY_SCORE
            and PREFERRED_SPREAD_MIN_DTE <= f.days_to_expiry <= PREFERRED_SPREAD_MAX_DTE
            and delta is not None
            and SPREAD_BUY_LEG_MIN_DELTA <= delta <= SPREAD_BUY_LEG_MAX_DELTA
            and not f.is_iv_outlier
        ):
            output.append(contract)
    return output


def filter_spread_sell_leg_candidates(
    contracts: list[OptionContract],
    features: dict[str, OptionFeatures],
    option_type: str,
    buy_leg: OptionContract,
) -> list[OptionContract]:
    output: list[OptionContract] = []
    for contract in contracts:
        f = features.get(contract.tradingsymbol)
        delta = abs(contract.delta) if contract.delta is not None else None
        valid_strike = contract.strike > buy_leg.strike if option_type == "CE" else contract.strike < buy_leg.strike
        if (
            contract.option_type == option_type
            and contract.expiry == buy_leg.expiry
            and valid_strike
            and f is not None
            and f.is_tradeable
            and f.liquidity_score >= MIN_SELL_LEG_LIQUIDITY_SCORE
            and delta is not None
            and SPREAD_SELL_LEG_MIN_DELTA <= delta <= SPREAD_SELL_LEG_MAX_DELTA
        ):
            output.append(contract)
    return output


def _long_candidate_ok(
    contract: OptionContract,
    features: dict[str, OptionFeatures],
) -> bool:
    f = features.get(contract.tradingsymbol)
    if f is None or not f.is_tradeable:
        return False
    delta = contract.delta
    moneyness = f.moneyness_pct
    if contract.option_type == "CE":
        effective_delta = delta if delta is not None else DEFAULT_OPTION_DELTA
        delta_ok = LONG_CALL_MIN_DELTA <= effective_delta <= LONG_CALL_MAX_DELTA
        itm_ok = moneyness is not None and -0.02 <= moneyness <= 0
    else:
        effective_delta = delta if delta is not None else -DEFAULT_OPTION_DELTA
        delta_ok = LONG_PUT_MIN_DELTA <= effective_delta <= LONG_PUT_MAX_DELTA
        itm_ok = moneyness is not None and 0 <= moneyness <= 0.02
    return (
        delta_ok
        and itm_ok
        and PREFERRED_LONG_MIN_DTE <= f.days_to_expiry <= PREFERRED_LONG_MAX_DTE
        and (f.spread_pct is None or f.spread_pct <= MAX_LONG_OPTION_SPREAD_PCT)
        and f.liquidity_score >= MIN_LIQUIDITY_SCORE
        and (f.theta_burn_pct_per_day is None or f.theta_burn_pct_per_day <= MAX_THETA_BURN_PCT_PER_DAY_HARD)
        and not f.is_iv_outlier
        and contract.last_price > 0
    )
