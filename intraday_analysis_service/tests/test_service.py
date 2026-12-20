from __future__ import annotations

from datetime import date, datetime, time

from intraday_analysis_service import jobs
from intraday_analysis_service.live.market import IST
from intraday_analysis_service.scheduler import Scheduler, due_jobs

MON = date(2026, 12, 21)


def at(h, m, s=0, day=MON):
    return datetime.combine(day, time(h, m, s), tzinfo=IST)


def test_registry_times():
    assert {j.id: j.at for j in jobs.JOBS.values()} == {
        "momentum-plan": time(9, 46), "momentum-enter": time(14, 45), "momentum-exit": time(15, 15)}


def test_due_jobs_only_at_their_minute_and_weekdays():
    assert [j.id for j in due_jobs(at(9, 46, 10), set(), {})] == ["momentum-plan"]
    assert due_jobs(at(9, 45, 59), set(), {}) == []
    assert due_jobs(at(9, 46, 10), {(MON, "momentum-plan")}, {}) == []
    assert due_jobs(at(9, 46, day=date(2026, 12, 19)), set(), {}) == []   # Saturday


def test_failed_job_retries_next_minutes_then_gives_up():
    clock = {"now": at(14, 45, 5)}
    calls = []
    sched = Scheduler(clock=lambda: clock["now"], runner=lambda job_id: (calls.append(job_id) or ({}, False)))
    assert sched.tick() == ["momentum-enter"]
    clock["now"] = at(14, 45, 40)
    assert sched.tick() == []                     # same minute: wait
    clock["now"] = at(14, 46, 2)
    assert sched.tick() == ["momentum-enter"]
    clock["now"] = at(14, 47, 2)
    assert sched.tick() == ["momentum-enter"]     # third and last attempt
    clock["now"] = at(14, 48, 2)
    assert sched.tick() == []
    assert calls == ["momentum-enter"] * 3 and (MON, "momentum-enter") in sched.done


def test_successful_job_runs_once():
    clock = {"now": at(15, 15, 3)}
    sched = Scheduler(clock=lambda: clock["now"], runner=lambda job_id: ({}, True))
    assert sched.tick() == ["momentum-exit"]
    clock["now"] = at(15, 16, 3)
    assert sched.tick() == []


def test_run_job_reports_exceptions_instead_of_raising(monkeypatch):
    def boom():
        raise RuntimeError("kite down")
    monkeypatch.setitem(jobs.JOBS, "momentum-plan", jobs.Job("momentum-plan", time(9, 46), "X", "", boom))
    result, ok = jobs.run_job("momentum-plan")
    assert not ok and result["error"] == "kite down"
