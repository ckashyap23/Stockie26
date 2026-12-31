from __future__ import annotations


from dataclasses import dataclass


DEFAULT_OPTION_DELTA = 0.58


@dataclass(frozen=True)
class DeltaAdjustedLevels:
    entry_price: float
    underlying_price: float
    option_delta: float
    target_price: float
    stop_loss_price: float
    target_move: float
    stop_loss_move: float


@dataclass(frozen=True)
class AnchoredCascadeLevels:
    base_price: float
    target_price: float
    stop_loss_price: float
    completed_targets: int


def compute_delta_adjusted_levels(
    entry_price: float,
    underlying_price: float,
    option_delta: float | None,
    target_pct: float,
    stop_loss_pct: float,
) -> DeltaAdjustedLevels:
    entry = float(entry_price)
    underlying = float(underlying_price)
    if entry <= 0:
        raise ValueError("entry_price must be greater than zero")
    if underlying <= 0:
        raise ValueError("underlying_price must be greater than zero")
    if float(target_pct) <= 0:
        raise ValueError("target_pct must be greater than zero")
    if float(stop_loss_pct) <= 0:
        raise ValueError("stop_loss_pct must be greater than zero")

    delta = abs(float(option_delta)) if option_delta is not None else DEFAULT_OPTION_DELTA
    if not 0 < delta <= 1:
        delta = DEFAULT_OPTION_DELTA

    target_move = delta * underlying * float(target_pct)
    stop_loss_move = delta * underlying * float(stop_loss_pct)
    return DeltaAdjustedLevels(
        entry_price=entry,
        underlying_price=underlying,
        option_delta=delta,
        target_price=entry + target_move,
        stop_loss_price=max(0.0, entry - stop_loss_move),
        target_move=target_move,
        stop_loss_move=stop_loss_move,
    )


# Each target after the first asks for a smaller NIFTY move: T1 the full move (0.6%), T2 half (0.3%), then a
# quarter (0.15%) for every target after. NIFTY rarely keeps running at the same pace all day.
TARGET_STEP_FACTORS = (1.0, 0.5, 0.25)
# After a target is hit the stop sits halfway back down the leg that reached it: half that leg's profit is
# locked and a small dip does not close the trade.
STOP_RETRACEMENT = 0.5


def target_step_factor(target_number: int) -> float:
    """Size of the leg up to target target_number (1 = T1), as a fraction of the first move."""
    return TARGET_STEP_FACTORS[min(max(int(target_number), 1), len(TARGET_STEP_FACTORS)) - 1]


def compute_anchored_cascade_levels(
    base_price: float,
    initial_target_move: float,
    completed_targets: int,
) -> AnchoredCascadeLevels:
    """Levels after target number completed_targets is hit at base_price (the target's level).

    Next target: base + move x the next leg's factor (shrinking 1, 0.5, 0.25, 0.25 ...).
    Stop: halfway back down the leg just completed, so it only ever rises.
    2026-12-31: entry 286.55, move 84.93, T1 371.48 hit -> T2 413.95, stop 329.01.
    """
    if float(base_price) <= 0:
        raise ValueError("base_price must be greater than zero")
    if float(initial_target_move) <= 0:
        raise ValueError("initial_target_move must be greater than zero")
    if int(completed_targets) < 1:
        raise ValueError("completed_targets counts the target just hit, so it starts at 1")
    base = float(base_price)
    move = float(initial_target_move)
    n = int(completed_targets)
    leg = move * target_step_factor(n)
    return AnchoredCascadeLevels(
        base_price=base,
        target_price=base + move * target_step_factor(n + 1),
        stop_loss_price=max(0.0, base - STOP_RETRACEMENT * leg),
        completed_targets=n,
    )
