"""In-process scheduler: one long-running process that runs every job at its time.

    python -m intraday_analysis_service.scheduler              # runs until 15:30 IST today
    python -m intraday_analysis_service.scheduler --forever    # for an always-on host

The alternative to registering one Windows task per job. Each job runs at most once a day; a job that
fails is retried in each of the next RETRIES minutes (its steps are idempotent, so a retry is safe).
"""
from __future__ import annotations

import argparse
import logging
import threading
from datetime import date, datetime, time, timedelta

from intraday_analysis_service.jobs import JOBS, Job, run_job
from intraday_analysis_service.live.market import IST

log = logging.getLogger(__name__)
RETRIES = 2
DAY_END = time(15, 30)


def due_jobs(now: datetime, done: set[tuple[date, str]], failures: dict[tuple[date, str], int]) -> list[Job]:
    """Jobs to run in this minute. Pure function, so the timing rules are easy to test."""
    now = now.astimezone(IST)
    if now.weekday() >= 5:
        return []
    due = []
    for job in sorted(JOBS.values(), key=lambda j: j.at):
        key = (now.date(), job.id)
        if key in done:
            continue
        start = datetime.combine(now.date(), job.at, tzinfo=IST)
        tries = failures.get(key, 0)
        if start <= now < start + timedelta(minutes=1 + RETRIES) and now >= start + timedelta(minutes=tries):
            due.append(job)
    return due


class Scheduler:
    def __init__(self, clock=lambda: datetime.now(IST), runner=run_job) -> None:
        self._clock, self._runner = clock, runner
        self.done: set[tuple[date, str]] = set()
        self.failures: dict[tuple[date, str], int] = {}
        self._stop = threading.Event()

    def tick(self) -> list[str]:
        now = self._clock()
        ran = []
        for job in due_jobs(now, self.done, self.failures):
            key = (now.date(), job.id)
            _, ok = self._runner(job.id)
            ran.append(job.id)
            if ok:
                self.done.add(key)
            else:
                self.failures[key] = self.failures.get(key, 0) + 1
                if self.failures[key] > RETRIES:
                    self.done.add(key)
                    log.error("job %s gave up after %d attempts", job.id, self.failures[key])
        return ran

    def run(self, forever: bool = False, poll_seconds: float = 15) -> None:
        log.info("intraday scheduler started: %s", ", ".join(f"{j.id}@{j.at:%H:%M}" for j in JOBS.values()))
        while not self._stop.is_set():
            self.tick()
            if not forever and self._clock().time() >= DAY_END:
                break
            self._stop.wait(poll_seconds)
        log.info("intraday scheduler stopped")

    def stop(self) -> None:
        self._stop.set()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--forever", action="store_true", help="keep running across days")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    Scheduler().run(forever=args.forever)


if __name__ == "__main__":
    main()
