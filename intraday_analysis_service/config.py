"""Settings for the intraday service, read from its own .env (intraday_analysis_service/.env), never the repository root's.

On Railway there is no .env file: the service's Variables (SUPABASE_CONN_STR, KITE_API_KEY) are the environment.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path

from dotenv import load_dotenv

SERVICE_ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = SERVICE_ROOT / "output"


def load_environment() -> None:
    """Load INTRADAY_ENV_FILE, or the service's own .env, without overriding variables already set."""
    path = Path(os.getenv("INTRADAY_ENV_FILE", str(SERVICE_ROOT / ".env")))
    if path.exists():
        load_dotenv(path, override=False)


def database_url() -> str:
    value = (os.getenv("SUPABASE_CONN_STR") or os.getenv("DATABASE_URL") or "").strip().strip('"').strip("'")
    if not value:
        raise RuntimeError("SUPABASE_CONN_STR is not set; put it in intraday_analysis_service/.env or set INTRADAY_ENV_FILE.")
    return value


def _pct(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw not in (None, "") else default


def _required_number(name: str) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        raise RuntimeError(f"{name} is not set; set it in the service's Variables (Railway) or intraday_analysis_service/.env.")
    try:
        return float(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a plain number, got {raw!r}") from None


def paper_capital() -> float:
    """PAPER_TRADING_CAPITAL, required: the paper account in rupees, e.g. 1000000."""
    value = _required_number("PAPER_TRADING_CAPITAL")
    if value <= 0:
        raise RuntimeError("PAPER_TRADING_CAPITAL must be greater than zero")
    return value


def momentum_capital_pct() -> float:
    """INTRADAY_CAPITAL_PCT, required: share of the capital an IntradayMomentum trade may spend on premium,
    a fraction in (0, 1], e.g. 0.5. Raise it to 1 once the strategy's hit rate has held above 70%."""
    value = _required_number("INTRADAY_CAPITAL_PCT")
    if not 0 < value <= 1:
        raise RuntimeError("INTRADAY_CAPITAL_PCT must be a fraction between 0 and 1, e.g. 0.5")
    return value


@dataclass(frozen=True)
class BacktestConfig:
    """Fixed before looking at results. Percentages are moves of the NIFTY index, as fractions."""

    target_pct: float = 0.006            # NIFTY_TARGET_PCT
    stop_pct: float = 0.006              # SL_PCT_EFFECTIVE
    drift_candles: int = 3               # 09:15, 09:20, 09:25 -> opening read known at 09:30
    drift_threshold_pct: float = 0.002   # |drift| needed for a CALL / PUT bias
    first_entry: time = time(9, 35)      # earliest entry candle (the 09:30 candle can only signal)
    last_entry: time = time(14, 30)      # latest entry candle
    exit_time: time = time(15, 10)       # exit at the close of this candle (the system's close_1515)
    train_end: date = date(2025, 12, 31) # 2024-2025 to choose rules, 2026 only to check them
    model_version: str = "cascade_v1"
    underlying: str = "NIFTY"

    @classmethod
    def from_env(cls, **overrides) -> "BacktestConfig":
        values = dict(target_pct=_pct("NIFTY_TARGET_PCT", cls.target_pct),
                      stop_pct=_pct("SL_PCT_EFFECTIVE", cls.stop_pct))
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)
