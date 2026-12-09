"""Nucleus background scheduler (Phase 4.6): one process, separate from the API.

Run:      python -m workers.scheduler            (the production `scheduler` container)
One job:  python -m workers.scheduler run-once <job>
List:     python -m workers.scheduler list

Jobs (each can be switched off; see DEPLOYMENT.md, "Scheduled jobs"):

  outbox             every LEAVE_OUTBOX_POLL_SECONDS (15): deliver due leave notifications
  outbox-recovery    every 10 min: requeue events stuck in ``processing`` > 15 min
  approval-reminders daily at 11:00 (APP_TIMEZONE): one in-app reminder per day to the
                     assigned approver for each request pending at least the policy's
                     approval_reminder_after_days (2)
  accrual            monthly on the 1st at 02:30: ``accrue-due`` from LEAVE_ACCRUAL_START_PERIOD
                     (the go-live month; the job is off until it is set): 2 days a month,
                     joining/leaving months pro rata, never above 60
  year-end           1 January at 00:30: use HR's policy for the new year if published, else
                     copy last year's; then carry the whole EL balance forward (no expiry;
                     refuses if either policy would expire leave)

Calendar jobs never run because the process started; only at their scheduled time.

Expiry notices and any payroll/encashment payment are deliberately not scheduled: EL does
not expire, and encashment is marked by an HR Admin (Nucleus does not pay).

Safety:

* Jobs run one at a time in this process, so a job never overlaps itself here; the next
  run of an interval job is scheduled from when the previous one finished.
* Each job holds a PostgreSQL advisory lock while it runs, so a second scheduler or a
  manual ``run-once`` of the same job is skipped instead of running in parallel.
* SIGINT and SIGTERM set a stop flag: no new job starts, the outbox and recovery jobs
  stop between events, and other jobs finish their current run (per-employee/per-item
  transactions; every job is idempotent, so an interrupted run is safe to repeat).
* Logs name jobs, durations, counts and ids only: no personal data or secrets.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone, tzinfo
from typing import Callable, Iterator

logger = logging.getLogger("nucleus.scheduler")

IST = timezone(timedelta(hours=5, minutes=30), "IST")
_LOCK_NAMESPACE = 0x4E43  # "NC": keeps these advisory-lock keys apart from any others


# --- configuration ----------------------------------------------------------------------------


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")


def _env_number(name: str, default: float, minimum: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum:g}")
    return value


def _env_time(name: str, default: str) -> dtime:
    raw = os.getenv(name, "").strip() or default
    try:
        hours, minutes = raw.split(":")
        return dtime(int(hours), int(minutes))
    except ValueError as exc:
        raise ValueError(f"{name} must be HH:MM (24-hour)") from exc


def company_timezone() -> tzinfo:
    """APP_TIMEZONE (IANA name) when available, otherwise India Standard Time.

    Same convention as the assistant's dates (services/ai/graph.py).
    """
    name = os.getenv("APP_TIMEZONE", "").strip()
    if name:
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(name)
        except Exception:
            logger.warning("APP_TIMEZONE %r is not available; using UTC+05:30", name)
    return IST


# --- schedules --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Every:
    """Run, then wait ``seconds`` after the run finished (never back-to-back catch-up)."""

    seconds: float

    def first(self, now: datetime) -> datetime:
        return now

    def after_success(self, started: datetime, finished: datetime) -> datetime:
        return finished + timedelta(seconds=self.seconds)

    def describe(self) -> str:
        return f"every {self.seconds:g} s"


@dataclass(frozen=True)
class DailyAt:
    """Once per local day at ``at``. Never runs at startup: a start after ``at`` waits
    for tomorrow (reminders whose due date has passed are still picked up then)."""

    at: dtime

    def first(self, now: datetime) -> datetime:
        today = now.replace(hour=self.at.hour, minute=self.at.minute, second=0, microsecond=0)
        return today if now < today else today + timedelta(days=1)

    def after_success(self, started: datetime, finished: datetime) -> datetime:
        nxt = (started + timedelta(days=1)).replace(
            hour=self.at.hour, minute=self.at.minute, second=0, microsecond=0
        )
        return nxt

    def describe(self) -> str:
        return f"daily at {self.at:%H:%M}"


@dataclass(frozen=True)
class YearlyAt:
    """Once a year on 1 January at ``at``; never at startup."""

    at: dtime

    def _start(self, year: int, tz) -> datetime:
        return datetime(year, 1, 1, self.at.hour, self.at.minute, tzinfo=tz)

    def first(self, now: datetime) -> datetime:
        this_year = self._start(now.year, now.tzinfo)
        return this_year if now < this_year else self._start(now.year + 1, now.tzinfo)

    def after_success(self, started: datetime, finished: datetime) -> datetime:
        return self._start(started.year + 1, started.tzinfo)

    def describe(self) -> str:
        return f"yearly on 1 January at {self.at:%H:%M}"


@dataclass(frozen=True)
class MonthlyAt:
    """Once per local month, on the 1st at ``at``. Never runs at startup: a start after
    that waits for next month's 1st (``accrue-due`` then credits every completed month,
    so a missed run is caught up by the next one)."""

    at: dtime

    def _month_start(self, year: int, month: int, tz) -> datetime:
        return datetime(year, month, 1, self.at.hour, self.at.minute, tzinfo=tz)

    def first(self, now: datetime) -> datetime:
        this_month = self._month_start(now.year, now.month, now.tzinfo)
        if now < this_month:
            return this_month
        year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
        return self._month_start(year, month, now.tzinfo)

    def after_success(self, started: datetime, finished: datetime) -> datetime:
        year, month = (started.year + 1, 1) if started.month == 12 else (started.year, started.month + 1)
        return self._month_start(year, month, started.tzinfo)

    def describe(self) -> str:
        return f"monthly on the 1st at {self.at:%H:%M}"


# --- jobs -------------------------------------------------------------------------------------


@dataclass
class JobContext:
    now: datetime                     # job start, company time zone
    should_stop: Callable[[], bool]


@dataclass
class Job:
    name: str
    schedule: Every | DailyAt | MonthlyAt | YearlyAt
    run: Callable[[JobContext], str]  # returns a short summary for the log
    enabled: bool = True
    next_due: datetime | None = field(default=None, repr=False)


def _session_factory():
    from database import SessionLocal

    return SessionLocal


def _register_models() -> None:
    # Models referenced by leave foreign keys must be imported before the first query.
    import models.employeeDetails  # noqa: F401
    import models.leaves  # noqa: F401
    import models.user  # noqa: F401


def run_outbox(ctx: JobContext, *, session_factory=None, batch_limit: int | None = None) -> str:
    """Deliver due outbox events one at a time; stop between events on shutdown."""
    from workers.leave_outbox_worker import run as deliver

    factory = session_factory or _session_factory()
    limit = batch_limit or int(_env_number("LEAVE_OUTBOX_BATCH_LIMIT", 100, 1))
    processed = 0
    for _ in range(limit):
        if ctx.should_stop():
            break
        outcomes = deliver(factory, limit=1)
        if not outcomes:
            break
        outcome = outcomes[0]
        if outcome.status != "processed":
            logger.warning(
                "outbox event %s ended %s after %s attempt(s)",
                outcome.outbox_id, outcome.status, outcome.attempt_count,
            )
            break
        processed += 1
    return f"processed={processed}"


def run_outbox_recovery(ctx: JobContext, *, session_factory=None) -> str:
    from services.leave.outbox_recovery import recover_stale_outbox

    result = recover_stale_outbox(
        session_factory or _session_factory(),
        stale_after=timedelta(minutes=_env_number("SCHEDULER_OUTBOX_STALE_MINUTES", 15, 5)),
        limit=int(_env_number("SCHEDULER_OUTBOX_RECOVERY_BATCH", 50, 1)),
        should_stop=ctx.should_stop,
    )
    for outbox_id in result.requeued:
        logger.info("outbox event %s requeued after being stuck in processing", outbox_id)
    if result.at_limit:
        logger.warning(
            "%s stuck outbox event(s) are at the attempt limit; left for an operator "
            "(python -m services.leave.commands requeue-outbox --outbox-id <id>)",
            result.at_limit,
        )
    return f"requeued={len(result.requeued)} at_limit={result.at_limit}"


def _leave_command(argv: list[str], *, session_factory=None) -> str:
    from services.leave.commands import execute_command

    return execute_command(argv, session_factory=session_factory or _session_factory())


def run_approval_reminders(ctx: JobContext, *, session_factory=None) -> str:
    # Local calendar date in APP_TIMEZONE (not the container's UTC date) and the exact run
    # moment: requests pending at least the policy's days by now get today's reminder.
    return _leave_command(
        ["approval-reminders", "--on", ctx.now.date().isoformat(), "--at", ctx.now.isoformat()],
        session_factory=session_factory,
    )


def accrual_start_period() -> date | None:
    """LEAVE_ACCRUAL_START_PERIOD (YYYY-MM, the go-live month) as that month's last day."""
    raw = os.getenv("LEAVE_ACCRUAL_START_PERIOD", "").strip()
    if not raw:
        return None
    try:
        year, month = (int(part) for part in raw.split("-"))
        start = date(year, month, 1)
    except ValueError as exc:
        raise ValueError("LEAVE_ACCRUAL_START_PERIOD must be YYYY-MM (the go-live month)") from exc
    if start < date(2026, 1, 1):
        raise ValueError("LEAVE_ACCRUAL_START_PERIOD must be 2026-01 or later")
    import calendar

    return start.replace(day=calendar.monthrange(year, month)[1])


def run_accrual(ctx: JobContext, *, session_factory=None) -> str:
    start = accrual_start_period()
    if start is None:
        raise ValueError("LEAVE_ACCRUAL_START_PERIOD is not set; accrual will not back-credit")
    return _leave_command(
        ["accrue-due", "--as-of", ctx.now.date().isoformat(), "--from-period", start.isoformat()],
        session_factory=session_factory,
    )


def _year_end_carries_everything(leave_year: int, session_factory) -> bool:
    from sqlalchemy import select

    from models.leave_policy import nc_leave_policy, nc_leave_type

    session = (session_factory or _session_factory())()
    try:
        row = session.execute(
            select(nc_leave_type.allow_carry_forward, nc_leave_type.expires_at_leave_year_end)
            .join(nc_leave_policy, nc_leave_policy.leave_policy_id == nc_leave_type.leave_policy_id)
            .where(nc_leave_policy.effective_from == date(leave_year, 1, 1), nc_leave_type.type_code == "EL")
        ).first()
    finally:
        session.close()
    return row is not None and row[0] is True and row[1] is False


def _ensure_new_year_policy(leave_year: int, session_factory) -> str:
    """Use HR's policy for ``leave_year`` if published, else copy last year's (committed)."""
    from services.leave.policy_service import ensure_year_policy

    session = (session_factory or _session_factory())()
    try:
        result = ensure_year_policy(session, leave_year)
        session.commit()
        logger.info("leave policy %s for %s: version %s (%s)", result.leave_policy_id, leave_year,
                    result.version_number, result.status)
        return result.status
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def run_year_end(ctx: JobContext, *, session_factory=None) -> str:
    """Close last year: make sure the new year's policy exists, then carry the whole EL balance
    forward. Never expires leave; any policy that would expire leave stops the job first."""
    closing = ctx.now.year - 1
    if not _year_end_carries_everything(closing, session_factory):
        raise ValueError(
            f"EL policy for {closing} is missing or would expire leave at year end; not running"
        )
    policy = _ensure_new_year_policy(closing + 1, session_factory)
    # December's credit must be in the closing year before it is carried forward; otherwise the
    # 02:30 accrual run would add it to a year that is already closed. accrue-due is
    # idempotent, so the scheduled accrual run later simply replays it.
    december = ""
    if _env_bool("SCHEDULER_ACCRUAL_ENABLED", True) and accrual_start_period() is not None:
        december = f"{run_accrual(ctx, session_factory=session_factory)}; "
    carried = _leave_command(["year-end", "--year", str(closing)], session_factory=session_factory)
    return f"policy {closing + 1} {policy}; {december}{carried}"


def build_jobs() -> list[Job]:
    """The production job list, from environment settings (validated here)."""
    return [
        Job("outbox", Every(_env_number("LEAVE_OUTBOX_POLL_SECONDS", 15, 1)), run_outbox,
            _env_bool("SCHEDULER_OUTBOX_ENABLED", True)),
        Job("outbox-recovery", Every(_env_number("SCHEDULER_OUTBOX_RECOVERY_INTERVAL_SECONDS", 600, 60)),
            run_outbox_recovery, _env_bool("SCHEDULER_OUTBOX_RECOVERY_ENABLED", True)),
        Job("approval-reminders", DailyAt(_env_time("SCHEDULER_APPROVAL_REMINDERS_AT", "11:00")),
            run_approval_reminders, _env_bool("SCHEDULER_APPROVAL_REMINDERS_ENABLED", True)),
        # On only once the go-live month is configured (no automatic back-credit).
        Job("accrual", MonthlyAt(_env_time("SCHEDULER_ACCRUAL_AT", "02:30")), run_accrual,
            _env_bool("SCHEDULER_ACCRUAL_ENABLED", True) and accrual_start_period() is not None),
        Job("year-end", YearlyAt(_env_time("SCHEDULER_YEAR_END_AT", "00:30")), run_year_end,
            _env_bool("SCHEDULER_YEAR_END_ENABLED", True)),
    ]


# --- cross-process overlap protection ------------------------------------------------------------


def lock_key(job_name: str) -> int:
    """Stable 64-bit advisory-lock key for a job name."""
    return (_LOCK_NAMESPACE << 32) | zlib.crc32(job_name.encode("utf-8"))


@contextmanager
def job_lock(job_name: str, engine=None) -> Iterator[bool]:
    """Hold a PostgreSQL session advisory lock for the job; yields False if taken.

    The lock lives on its own connection and is released when the job ends or the
    connection drops (e.g. the container is killed), so a crash never leaves it held.
    """
    if engine is None:
        from database import engine as app_engine

        engine = app_engine
    if engine.dialect.name != "postgresql":
        yield True
        return
    from sqlalchemy import text

    key = lock_key(job_name)
    with engine.connect() as connection:
        acquired = bool(connection.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar())
        connection.commit()
        try:
            yield acquired
        finally:
            if acquired:
                connection.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                connection.commit()


# --- the loop -----------------------------------------------------------------------------------


def _safe_error(exc: BaseException) -> str:
    """Exception text without database detail (which can contain row values)."""
    from services.leave.commands import EmployeeBatchError

    if isinstance(exc, (EmployeeBatchError, ValueError)) and not type(exc).__module__.startswith("sqlalchemy"):
        return f"{type(exc).__name__}: {str(exc)[:1000]}"
    return type(exc).__name__


class Scheduler:
    def __init__(
        self,
        jobs: list[Job],
        *,
        tz: tzinfo | None = None,
        clock: Callable[[], datetime] | None = None,
        stop: threading.Event | None = None,
        lock: Callable[[str], object] = job_lock,
        retry_seconds: float | None = None,
        max_wait: float = 60.0,
    ):
        self.jobs = [job for job in jobs if job.enabled]
        self.tz = tz or company_timezone()
        self._clock = clock or (lambda: datetime.now(self.tz))
        self.stop = stop or threading.Event()
        self._lock = lock
        self.retry = timedelta(seconds=retry_seconds if retry_seconds is not None
                               else _env_number("SCHEDULER_RETRY_SECONDS", 900, 10))
        self.max_wait = max_wait

    def now(self) -> datetime:
        return self._clock().astimezone(self.tz)

    def request_stop(self, signum=None, _frame=None) -> None:
        if not self.stop.is_set():
            name = signal.Signals(signum).name if signum else "request"
            logger.info("Shutdown requested (%s): no new jobs will start", name)
        self.stop.set()

    def install_signal_handlers(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, self.request_stop)

    def run_job(self, job: Job) -> bool:
        """Run one job now under its lock. Returns True when it completed."""
        started = self.now()
        with self._lock(job.name) as acquired:
            if not acquired:
                logger.warning("job %s skipped: already running in another process", job.name)
                job.next_due = started + self.retry
                return False
            logger.info("job %s started", job.name)
            t0 = time.monotonic()
            try:
                summary = job.run(JobContext(now=started, should_stop=self.stop.is_set))
            except Exception as exc:  # noqa: BLE001 - the loop must survive any job failure
                job.next_due = self.now() + self.retry
                logger.error("job %s failed after %.1f s: %s; retry at %s", job.name,
                             time.monotonic() - t0, _safe_error(exc), job.next_due.isoformat())
                logger.debug("job %s failure detail", job.name, exc_info=True)
                return False
        finished = self.now()
        job.next_due = job.schedule.after_success(started, finished)
        logger.info("job %s finished in %.1f s: %s; next %s", job.name,
                    time.monotonic() - t0, summary, job.next_due.isoformat())
        return True

    def run_forever(self) -> None:
        start = self.now()
        for job in self.jobs:
            job.next_due = job.schedule.first(start)
            logger.info("job %s scheduled %s (time zone %s); first run %s",
                        job.name, job.schedule.describe(), self.tz, job.next_due.isoformat())
        if not self.jobs:
            logger.warning("No scheduled jobs are enabled; waiting for shutdown")
        while not self.stop.is_set():
            now = self.now()
            due = sorted((j for j in self.jobs if j.next_due <= now), key=lambda j: j.next_due)
            for job in due:
                if self.stop.is_set():
                    break
                self.run_job(job)
            if self.stop.is_set():
                break
            upcoming = min((j.next_due for j in self.jobs), default=None)
            wait = self.max_wait if upcoming is None else (upcoming - self.now()).total_seconds()
            self.stop.wait(max(0.0, min(wait, self.max_wait)))
        logger.info("Scheduler stopped")


# --- command line --------------------------------------------------------------------------------


def _configure_logging() -> None:
    logging.basicConfig(
        level=os.getenv("SCHEDULER_LOG_LEVEL", os.getenv("LEAVE_OUTBOX_LOG_LEVEL", "INFO")).upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def main(argv: list[str] | None = None, *, only: tuple[str, ...] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m workers.scheduler")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="run the scheduler (default)")
    once = sub.add_parser("run-once", help="run one job now, under its lock, and exit")
    once.add_argument("job")
    sub.add_parser("list", help="show jobs, schedules and whether they are enabled")
    args = parser.parse_args(argv)
    _configure_logging()

    jobs = build_jobs()
    if only is not None:
        jobs = [job for job in jobs if job.name in only]
    tz = company_timezone()

    if args.command == "list":
        for job in jobs:
            print(f"{job.name:20} {'enabled ' if job.enabled else 'disabled'} {job.schedule.describe()} ({tz})")
        return 0

    _register_models()
    if args.command == "run-once":
        job = next((j for j in jobs if j.name == args.job), None)
        if job is None:
            parser.error(f"unknown job {args.job!r}; choose from {', '.join(j.name for j in jobs)}")
        scheduler = Scheduler([Job(job.name, job.schedule, job.run)], tz=tz)  # runs even if disabled
        scheduler.install_signal_handlers()
        return 0 if scheduler.run_job(scheduler.jobs[0]) else 1

    scheduler = Scheduler(jobs, tz=tz)
    scheduler.install_signal_handlers()
    logger.info("Scheduler started (pid %s)", os.getpid())
    try:
        scheduler.run_forever()
    finally:
        from database import engine

        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
