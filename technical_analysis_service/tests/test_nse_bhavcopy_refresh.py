from datetime import date
from unittest.mock import patch

import pytest

from technical_analysis_service.scheduled_jobs import JOBS
from technical_analysis_service.scripts.daily_NIFTY import daily_market_refresh as refresh
from technical_analysis_service.scripts.daily_NIFTY.daily_nse_bhavcopy import bhavcopy_window, run_nse_bhavcopy_refresh


def test_window_is_inclusive_and_ends_on_the_given_date():
    assert bhavcopy_window(date(2026, 12, 11)) == (date(2026, 12, 5), date(2026, 12, 11))
    assert bhavcopy_window(date(2026, 12, 11), 1) == (date(2026, 12, 11), date(2026, 12, 11))
    with pytest.raises(ValueError):
        bhavcopy_window(date(2026, 12, 11), 0)


def test_market_refresh_refetches_a_trailing_bhavcopy_window_but_never_narrows_an_explicit_range():
    assert refresh._nse_window_start(date(2026, 12, 10), date(2026, 12, 10)) == date(2026, 12, 4)
    assert refresh._nse_window_start(date(2026, 11, 1), date(2026, 12, 10)) == date(2026, 11, 1)


def test_one_failing_backfill_does_not_stop_the_other():
    with patch('technical_analysis_service.scripts.backfill_NIFTY.backfill_nifty_option_pcr.run_backfill_nifty_option_pcr',
               side_effect=RuntimeError('nse down')), \
         patch('technical_analysis_service.scripts.backfill_NIFTY.backfill_nifty_oi_regime.run_backfill_nifty_oi_regime',
               return_value={'updated': 3}) as oi:
        summary = run_nse_bhavcopy_refresh(date(2026, 12, 5), date(2026, 12, 11))
    assert summary['nifty_option_pcr'] == {'error': 'nse down'}
    assert summary['nifty_oi_regime'] == {'updated': 3}
    oi.assert_called_once_with(date(2026, 12, 5), date(2026, 12, 11))


def test_morning_job_runs_before_the_prediction_without_blocking_it():
    _, workflow, args, earliest, latest, deps = JOBS['nse-bhavcopy']
    assert workflow == '@scripts.daily_NIFTY.daily_nse_bhavcopy' and args == [] and deps == []
    assert earliest < latest < JOBS['prediction'][3]
    assert 'nse-bhavcopy' not in JOBS['prediction'][5]
