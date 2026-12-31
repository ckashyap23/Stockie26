from technical_analysis_service.execution.cascade import (
    DEFAULT_OPTION_DELTA,
    compute_anchored_cascade_levels,
    compute_delta_adjusted_levels,
)


def test_delta_adjusted_levels_match_underlying_move_policy() -> None:
    levels = compute_delta_adjusted_levels(
        entry_price=387,
        underlying_price=23_000,
        option_delta=0.58,
        target_pct=0.006,
        stop_loss_pct=0.004,
    )

    assert round(levels.target_price, 2) == 467.04
    assert round(levels.stop_loss_price, 2) == 333.64


def test_delta_adjusted_levels_use_default_for_missing_or_invalid_delta() -> None:
    missing = compute_delta_adjusted_levels(100, 20_000, None, 0.006, 0.004)
    invalid = compute_delta_adjusted_levels(100, 20_000, 1.5, 0.006, 0.004)

    assert missing.option_delta == DEFAULT_OPTION_DELTA
    assert invalid.option_delta == DEFAULT_OPTION_DELTA


def test_first_target_sets_a_half_step_target_and_a_stop_halfway_up_the_first_leg() -> None:
    # 2026-12-31: entry 286.55, move 84.93 (0.6% of NIFTY x delta) -> T1 371.48. Hitting T1: T2 is a 0.3% step,
    # the stop is halfway between entry and T1 (it was 278.06, below the entry, under the old widening rule).
    levels = compute_anchored_cascade_levels(base_price=371.48, initial_target_move=84.93, completed_targets=1)
    assert round(levels.target_price, 2) == 413.95
    assert round(levels.stop_loss_price, 2) == 329.01


def test_later_targets_shrink_to_a_quarter_step_and_the_stop_keeps_rising() -> None:
    t2 = compute_anchored_cascade_levels(413.945, 84.93, 2)  # T2 hit: next step a quarter, stop mid T1-T2
    assert round(t2.target_price, 2) == 435.18 and round(t2.stop_loss_price, 2) == 392.71
    t3 = compute_anchored_cascade_levels(t2.target_price, 84.93, 3)  # every later step stays a quarter
    assert round(t3.target_price - t2.target_price, 4) == round(84.93 * 0.25, 4)
    assert round(t3.stop_loss_price, 4) == round(t2.target_price - 84.93 * 0.125, 4)
    assert t3.stop_loss_price > t2.stop_loss_price and t3.completed_targets == 3


def test_completed_targets_must_count_the_target_just_hit() -> None:
    import pytest
    with pytest.raises(ValueError):
        compute_anchored_cascade_levels(371.48, 84.93, 0)
