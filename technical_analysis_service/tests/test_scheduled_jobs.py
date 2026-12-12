from datetime import datetime
import json
from zoneinfo import ZoneInfo

from technical_analysis_service.scheduled_jobs import JOBS, window_status, dependency_failures, redact
from technical_analysis_service.tasks import task_module


def test_all_scheduled_workflows_resolve_and_dependencies_exist():
    for _,workflow,_,earliest,latest,dependencies in JOBS.values():
        if not workflow.startswith('@'): assert task_module(workflow).startswith('technical_analysis_service.')
        assert earliest<=latest
        assert set(dependencies)<=set(JOBS)


def test_morning_entry_cannot_catch_up_in_afternoon():
    now=datetime(2026,11,9,15,57,tzinfo=ZoneInfo('Asia/Kolkata'))
    assert window_status(now,'09:27','09:45')=='SKIPPED_LATE'
    assert window_status(now.replace(hour=9,minute=27),'09:27','09:45') is None
    assert window_status(now.replace(hour=9,minute=26),'09:27','09:45')=='TOO_EARLY'


def test_dependencies_require_same_day_success(tmp_path):
    path=tmp_path/'open-gap.json'
    path.write_text(json.dumps(dict(date='2026-11-08',status='SUCCESS')))
    assert dependency_failures(['open-gap'],tmp_path,'2026-11-09')==['open-gap']
    path.write_text(json.dumps(dict(date='2026-11-09',status='BLOCKED_DEPENDENCY')))
    assert dependency_failures(['open-gap'],tmp_path,'2026-11-09')==['open-gap']
    path.write_text(json.dumps(dict(date='2026-11-09',status='SUCCESS')))
    assert dependency_failures(['open-gap'],tmp_path,'2026-11-09')==[]


def test_scheduler_logs_redact_credentials_and_redirect_tokens():
    safe=redact('password-secret https://example.test?api_key=abc&request_token=def',['password-secret'])
    assert 'password-secret' not in safe and 'abc' not in safe and 'def' not in safe


def test_automatic_token_refresh_does_not_bind_callback_port():
    import ast
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock
    source=Path(__file__).parents[1]/'scripts/daily_NIFTY/daily_get_kite_access_token.py'
    tree=ast.parse(source.read_text(encoding='utf-8'))
    function=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='get_kite_client')
    callback=Mock()
    namespace=dict(load_token=lambda:None,sys=SimpleNamespace(argv=['token.py']),kite=Mock(),
        AUTO_LOGIN=True,latest_access_token='test-only-token',start_callback_server=callback,
        automate_kite_login=Mock(),token_event=SimpleNamespace(wait=lambda timeout:True),TOKEN_WAIT_SECONDS=1)
    exec(compile(ast.Module(body=[function],type_ignores=[]),str(source),'exec'),namespace)
    namespace['get_kite_client']()
    callback.assert_not_called()
    namespace['automate_kite_login'].assert_called_once()


# ── waiting for prerequisites that are still running ─────────────────────────

from datetime import timedelta

from technical_analysis_service.scheduled_jobs import SOFT_WAITS, wait_for_dependencies, wait_while_in_progress

IST = ZoneInfo('Asia/Kolkata')
TODAY = '2026-12-11'


class Clock:
    """Fake clock; each sleep advances it and lets a test script status changes over time."""

    def __init__(self, start, status_dir, script=None):
        self.now, self.status_dir, self.script, self.sleeps = start, status_dir, dict(script or {}), []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)
        for at, (job, status) in list(self.script.items()):
            if self.now >= at:
                write(self.status_dir, job, status)
                del self.script[at]


def write(status_dir, job, status, date=TODAY):
    (status_dir / (job + '.json')).write_text(json.dumps(dict(date=date, status=status)))


def at(hh, mm, ss=0):
    return datetime(2026, 12, 11, hh, mm, ss, tzinfo=IST)


def test_friday_prediction_waits_for_the_running_option_snapshot_then_runs(tmp_path):
    write(tmp_path, 'option-snapshot', 'RUNNING')
    write(tmp_path, 'open-gap', 'SUCCESS')
    clock = Clock(at(9, 24, 7), tmp_path, {at(9, 26, 32): ('option-snapshot', 'SUCCESS')})
    waited = []
    failed = wait_for_dependencies(['option-snapshot', 'open-gap'], tmp_path, TODAY, at(9, 40), clock, clock.sleep,
                                   on_wait=waited.append)
    assert failed == [] and waited == [['option-snapshot']]
    assert at(9, 26, 32) <= clock.now < at(9, 26, 45)


def test_a_failed_prerequisite_blocks_without_waiting(tmp_path):
    write(tmp_path, 'option-snapshot', 'FAILED')
    write(tmp_path, 'open-gap', 'RUNNING')
    clock = Clock(at(9, 24), tmp_path)
    assert wait_for_dependencies(['option-snapshot', 'open-gap'], tmp_path, TODAY, at(9, 40), clock, clock.sleep) == \
        ['option-snapshot', 'open-gap']
    assert clock.sleeps == []


def test_a_prerequisite_that_never_started_today_blocks_without_waiting(tmp_path):
    write(tmp_path, 'option-snapshot', 'SUCCESS', date='2026-12-10')
    clock = Clock(at(9, 24), tmp_path)
    assert wait_for_dependencies(['option-snapshot'], tmp_path, TODAY, at(9, 40), clock, clock.sleep) == ['option-snapshot']
    assert clock.sleeps == []


def test_waiting_stops_at_the_deadline_and_blocks(tmp_path):
    write(tmp_path, 'option-snapshot', 'RUNNING')
    clock = Clock(at(9, 24), tmp_path)
    assert wait_for_dependencies(['option-snapshot'], tmp_path, TODAY, at(9, 40), clock, clock.sleep) == ['option-snapshot']
    assert at(9, 40) <= clock.now < at(9, 40, 15)


def test_a_waiting_prerequisite_counts_as_in_progress_so_the_chain_follows(tmp_path):
    write(tmp_path, 'prediction', 'WAITING')
    clock = Clock(at(9, 27), tmp_path, {at(9, 26, 40): ('prediction', 'RUNNING'), at(9, 28): ('prediction', 'SUCCESS')})
    assert wait_for_dependencies(['prediction'], tmp_path, TODAY, at(9, 45), clock, clock.sleep) == []


def test_prerequisite_failing_while_waited_on_blocks(tmp_path):
    write(tmp_path, 'option-snapshot', 'RUNNING')
    clock = Clock(at(9, 24), tmp_path, {at(9, 25): ('option-snapshot', 'TIMEOUT')})
    assert wait_for_dependencies(['option-snapshot'], tmp_path, TODAY, at(9, 40), clock, clock.sleep) == ['option-snapshot']
    assert clock.now < at(9, 25, 15)


def test_email_soft_wait_returns_once_prediction_and_entry_are_done(tmp_path):
    write(tmp_path, 'prediction', 'SUCCESS')
    write(tmp_path, 'paper-entry', 'RUNNING')
    clock = Clock(at(9, 32), tmp_path, {at(9, 33): ('paper-entry', 'SUCCESS')})
    assert wait_while_in_progress(['prediction', 'paper-entry'], tmp_path, TODAY, at(9, 50), clock, clock.sleep) == []
    assert clock.now < at(9, 33, 15)


def test_email_soft_wait_does_not_wait_for_failed_or_blocked_jobs(tmp_path):
    write(tmp_path, 'prediction', 'BLOCKED_DEPENDENCY')
    write(tmp_path, 'paper-entry', 'BLOCKED_DEPENDENCY')
    clock = Clock(at(9, 32), tmp_path)
    assert wait_while_in_progress(['prediction', 'paper-entry'], tmp_path, TODAY, at(9, 50), clock, clock.sleep) == []
    assert clock.sleeps == []


def test_email_soft_wait_gives_up_at_its_deadline_and_still_sends(tmp_path):
    write(tmp_path, 'paper-entry', 'RUNNING')
    clock = Clock(at(9, 32), tmp_path)
    assert wait_while_in_progress(['prediction', 'paper-entry'], tmp_path, TODAY, at(9, 50), clock, clock.sleep) == ['paper-entry']
    assert at(9, 50) <= clock.now < at(9, 50, 15)


def test_soft_waits_refer_to_real_jobs_and_end_within_the_email_window():
    for job, (soft_jobs, until) in SOFT_WAITS.items():
        assert job in JOBS and set(soft_jobs) <= set(JOBS)
        assert JOBS[job][3] <= until <= JOBS[job][4]
