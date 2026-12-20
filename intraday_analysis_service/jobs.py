"""The service's scheduled jobs: one registry, run by Windows Task Scheduler or by the in-process scheduler.

    python -m intraday_analysis_service.jobs --list
    python -m intraday_analysis_service.jobs --job momentum-plan

All times are IST, Monday to Friday. Exchange holidays need no special case: the plan step finds no
candles and records NO_DATA, and the later steps find nothing planned.
"""
from __future__ import annotations

import argparse
import json
import logging
from dataclasses import dataclass
from datetime import time
from typing import Callable

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Job:
    id: str
    at: time
    strategy: str
    description: str
    run: Callable[[], tuple[dict, bool]]


def _momentum(step: str) -> Callable[[], tuple[dict, bool]]:
    def run() -> tuple[dict, bool]:
        from intraday_analysis_service.live.momentum_paper import run_step

        return run_step(step)
    return run


JOBS: dict[str, Job] = {j.id: j for j in (
    Job("momentum-plan", time(9, 46), "IntradayMomentum",
        "decide at 09:45 from the prediction, expiry calendar and morning move", _momentum("plan")),
    Job("momentum-enter", time(14, 45), "IntradayMomentum",
        "buy the at-the-money option of a planned day (window to 14:55)", _momentum("enter")),
    Job("momentum-exit", time(15, 15), "IntradayMomentum",
        "forced exit of the open option at 15:15", _momentum("exit")),
)}


def run_job(job_id: str) -> tuple[dict, bool]:
    job = JOBS[job_id]
    try:
        result, ok = job.run()
    except Exception as exc:  # noqa: BLE001 - a job failure is reported, never raised to the scheduler
        log.exception("job %s failed", job_id)
        result, ok = dict(job=job_id, status="ERROR", error=str(exc)), False
    log.info("job %s -> %s", job_id, result)
    return result, ok


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--job", choices=sorted(JOBS))
    g.add_argument("--list", action="store_true")
    args = p.parse_args(argv)
    if args.list:
        for j in sorted(JOBS.values(), key=lambda j: j.at):
            print(f"{j.at:%H:%M}  {j.id:<16} {j.strategy:<18} {j.description}")
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    result, ok = run_job(args.job)
    print(json.dumps(result, default=str))
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
