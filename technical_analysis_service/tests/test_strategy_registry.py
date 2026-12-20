from technical_analysis_service.analysis.cascade.strategies import ALL_PRODUCTION_STRATEGIES
from technical_analysis_service.analysis.strategy_registry import get_strategy_registry

PRODUCTION_STRATEGIES = {
    "ReversalCall",
    "UptrendSelloffCall",
    "DowntrendBounceCall",
    "TrendPullbackCall",
    "DowntrendContinuationPut",
    "UptrendExhaustionPut",
    "ReversalPut",
    "StreakContinuationCall",
}


def test_registry_holds_only_the_production_strategies():
    registry = get_strategy_registry()
    assert set(registry.variants) == PRODUCTION_STRATEGIES
    assert {registry.get_meta(name).strategy_type for name in registry.variants} == {"SIGNAL"}


def test_removed_research_strategies_are_gone():
    registry = get_strategy_registry()
    for name in (
        "PullbackCall_DeepWashout",
        "DeclineContinuationPut_ATR",
        "BreakdownPut_20d",
        "RsiReversion_6040",
        "DRIFT_PROBE_PUT",
        "BollingerMeanReversion",
        "MacroDirection",
    ):
        try:
            registry.get_meta(name)
        except KeyError:
            continue
        raise AssertionError(f"{name} should not remain in strategy metadata")


def test_every_generated_production_signal_is_registered():
    import pandas as pd

    registry = get_strategy_registry()
    frame = pd.DataFrame({"signal_date": pd.date_range("2026-01-01", periods=3)})
    emitted = set()
    for fn in ALL_PRODUCTION_STRATEGIES.values():
        emitted |= {col.replace("strategy_", "").replace("_signal", "") for col in fn(frame)}
    registry.validate_complete(emitted)
    assert emitted == PRODUCTION_STRATEGIES


def test_no_active_strategy_level_global_guards():
    assert not any("_Global" in name for name in get_strategy_registry().variants)
