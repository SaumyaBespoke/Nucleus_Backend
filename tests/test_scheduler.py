"""Phase 4.6: background scheduler, outbox recovery and production Compose wiring.

Unit tests drive the scheduler with a fake clock and fake jobs. Database tests use the
shared ``postgres_engine`` (schema ``leave_ledger_it`` on nucleus_alembic_scratch),
commit their own rows and delete exactly those rows afterwards.
"""

import itertools
import logging
import signal
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session, sessionmaker

from models.leave_notification import nc_leave_outbox, nc_notification
from models.user import nc_user
from services.leave.outbox_recovery import recover_stale_outbox
from services.leave.outbox_service import _retry_limits
from workers import scheduler as sched
from workers.scheduler import IST, DailyAt, Every, Job, JobContext, MonthlyAt, Scheduler

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc
_CODES = itertools.count(460000)


# --- helpers ----------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _scheduler_logger_enabled(monkeypatch):
    # Migration tests run Alembic in-process; its fileConfig() disables every logger that
    # already exists, which would hide the logs these tests assert on.
    monkeypatch.setattr(logging.getLogger("nucleus.scheduler"), "disabled", False)



class FakeClock:
    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> None:
        self.now += timedelta(**delta)


@contextmanager
def _always(name):
    yield True


@contextmanager
def _never(name):
    yield False


def _scheduler(jobs, clock, **kwargs):
    kwargs.setdefault("lock", _always)
    return Scheduler(jobs, tz=IST, clock=clock, retry_seconds=900, **kwargs)


# --- time zone and schedules ------------------------------------------------------------------


def test_time_zone_follows_app_timezone_with_ist_fallback(monkeypatch):
    monkeypatch.delenv("APP_TIMEZONE", raising=False)
    assert sched.company_timezone() is IST
    monkeypatch.setenv("APP_TIMEZONE", "Not/AZone")
    assert sched.company_timezone() is IST
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo("Asia/Kolkata")
    except Exception:
        pytest.skip("no IANA time zone data on this machine (the Docker image has it)")
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Kolkata")
    assert str(sched.company_timezone()) == "Asia/Kolkata"


def test_daily_and_monthly_jobs_never_run_at_startup():
    daily = DailyAt(time(9, 0))
    before = datetime(2026, 12, 9, 8, 0, tzinfo=IST)
    after = datetime(2026, 12, 9, 18, 0, tzinfo=IST)
    assert daily.first(before) == datetime(2026, 12, 9, 9, 0, tzinfo=IST)
    assert daily.first(after) == datetime(2026, 12, 10, 9, 0, tzinfo=IST)
    assert daily.after_success(after, after) == datetime(2026, 12, 10, 9, 0, tzinfo=IST)

    monthly = MonthlyAt(time(2, 30))
    assert monthly.first(datetime(2026, 12, 1, 1, 0, tzinfo=IST)) == datetime(2026, 12, 1, 2, 30, tzinfo=IST)
    assert monthly.first(datetime(2026, 12, 9, 18, 0, tzinfo=IST)) == datetime(2027, 1, 1, 2, 30, tzinfo=IST)
    assert monthly.after_success(datetime(2026, 12, 1, 2, 30, tzinfo=IST), None) == datetime(2027, 1, 1, 2, 30, tzinfo=IST)


def test_default_jobs_and_settings(monkeypatch):
    for name in ("SCHEDULER_ACCRUAL_ENABLED", "SCHEDULER_APPROVAL_REMINDERS_AT", "LEAVE_OUTBOX_POLL_SECONDS",
                 "LEAVE_ACCRUAL_START_PERIOD", "SCHEDULER_YEAR_END_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    jobs = {job.name: job for job in sched.build_jobs()}
    assert list(jobs) == ["outbox", "outbox-recovery", "approval-reminders", "accrual", "year-end"]
    # Accrual stays off until the go-live month is configured (no automatic back-credit).
    assert [jobs[n].enabled for n in jobs] == [True, True, True, False, True]
    assert jobs["outbox"].schedule == Every(15)
    assert jobs["outbox-recovery"].schedule == Every(600)
    assert jobs["approval-reminders"].schedule == DailyAt(time(11, 0))   # 11:00 APP_TIMEZONE
    assert jobs["accrual"].schedule == MonthlyAt(time(2, 30))
    assert jobs["year-end"].schedule == sched.YearlyAt(time(0, 30))

    monkeypatch.setenv("LEAVE_ACCRUAL_START_PERIOD", "2026-12")
    monkeypatch.setenv("SCHEDULER_APPROVAL_REMINDERS_AT", "07:45")
    jobs = {job.name: job for job in sched.build_jobs()}
    assert jobs["accrual"].enabled and jobs["approval-reminders"].schedule == DailyAt(time(7, 45))
    assert sched.accrual_start_period() == date(2026, 12, 31)
    monkeypatch.setenv("SCHEDULER_ACCRUAL_ENABLED", "false")
    assert not {job.name: job for job in sched.build_jobs()}["accrual"].enabled
    monkeypatch.delenv("SCHEDULER_ACCRUAL_ENABLED")

    for name, value in (("SCHEDULER_ACCRUAL_ENABLED", "maybe"), ("SCHEDULER_APPROVAL_REMINDERS_AT", "9am"),
                        ("LEAVE_OUTBOX_POLL_SECONDS", "0"), ("LEAVE_ACCRUAL_START_PERIOD", "2025-12"),
                        ("LEAVE_ACCRUAL_START_PERIOD", "December")):
        monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match=name):
            sched.build_jobs()
        monkeypatch.delenv(name)


def test_jobs_receive_the_local_date_not_the_utc_date(monkeypatch):
    seen = []
    monkeypatch.setattr(sched, "_leave_command", lambda argv, session_factory=None: seen.append(argv) or "ok")
    monkeypatch.setenv("LEAVE_ACCRUAL_START_PERIOD", "2026-12")
    # 20:00 UTC on 31 Dec is already 1 Jan in India.
    ctx = JobContext(now=datetime(2026, 12, 31, 20, 0, tzinfo=UTC).astimezone(IST), should_stop=lambda: False)
    sched.run_approval_reminders(ctx)
    sched.run_accrual(ctx)
    assert seen == [
        ["approval-reminders", "--on", "2027-01-01", "--at", "2027-01-01T01:30:00+05:30"],
        ["accrue-due", "--as-of", "2027-01-01", "--from-period", "2026-12-31"],
    ]


def test_accrual_never_back_credits_without_a_go_live_month(monkeypatch):
    monkeypatch.delenv("LEAVE_ACCRUAL_START_PERIOD", raising=False)
    monkeypatch.setattr(sched, "_leave_command", lambda *a, **k: pytest.fail("accrual must not run"))
    with pytest.raises(ValueError, match="LEAVE_ACCRUAL_START_PERIOD"):
        sched.run_accrual(JobContext(now=datetime(2027, 1, 1, 2, 30, tzinfo=IST), should_stop=lambda: False))


def test_year_end_runs_on_1_january_and_never_at_startup():
    yearly = sched.YearlyAt(time(0, 30))
    assert yearly.first(datetime(2026, 12, 9, 18, 0, tzinfo=IST)) == datetime(2027, 1, 1, 0, 30, tzinfo=IST)
    assert yearly.first(datetime(2027, 1, 1, 0, 10, tzinfo=IST)) == datetime(2027, 1, 1, 0, 30, tzinfo=IST)
    assert yearly.first(datetime(2027, 1, 1, 9, 0, tzinfo=IST)) == datetime(2028, 1, 1, 0, 30, tzinfo=IST)


def test_year_end_refuses_when_the_policy_would_expire_leave(monkeypatch):
    monkeypatch.delenv("LEAVE_ACCRUAL_START_PERIOD", raising=False)
    monkeypatch.setattr(sched, "_year_end_carries_everything", lambda year, factory: False)
    monkeypatch.setattr(sched, "_leave_command", lambda *a, **k: pytest.fail("must not run"))
    with pytest.raises(ValueError, match="would expire leave"):
        sched.run_year_end(JobContext(now=datetime(2027, 1, 1, 0, 30, tzinfo=IST), should_stop=lambda: False))
    seen = []
    monkeypatch.setattr(sched, "_year_end_carries_everything", lambda year, factory: seen.append(year) or True)
    monkeypatch.setattr(sched, "_ensure_new_year_policy",
                        lambda year, factory: seen.append(("policy", year)) or "created")
    monkeypatch.setattr(sched, "_leave_command", lambda argv, session_factory=None: seen.append(argv) or "ok")
    summary = sched.run_year_end(JobContext(now=datetime(2027, 1, 1, 0, 30, tzinfo=IST), should_stop=lambda: False))
    # Closing-year check, then the 2027 policy (HR's or a copy), then the carry-forward.
    assert seen == [2026, ("policy", 2027), ["year-end", "--year", "2026"]]
    assert summary == "policy 2027 created; ok"


def test_year_end_credits_december_before_carrying(monkeypatch):
    monkeypatch.setenv("LEAVE_ACCRUAL_START_PERIOD", "2026-12")
    monkeypatch.delenv("SCHEDULER_ACCRUAL_ENABLED", raising=False)
    seen = []
    monkeypatch.setattr(sched, "_year_end_carries_everything", lambda year, factory: True)
    monkeypatch.setattr(sched, "_ensure_new_year_policy", lambda year, factory: "existing")
    monkeypatch.setattr(sched, "_leave_command", lambda argv, session_factory=None: seen.append(argv[0]) or "ok")
    sched.run_year_end(JobContext(now=datetime(2027, 1, 1, 0, 30, tzinfo=IST), should_stop=lambda: False))
    assert seen == ["accrue-due", "year-end"]           # December credited, then carried


def test_manual_accrual_worker_never_back_credits(monkeypatch):
    from workers import leave_monthly_accrual

    calls = []
    monkeypatch.setattr(leave_monthly_accrual, "main", lambda argv: calls.append(argv))
    monkeypatch.delenv("LEAVE_ACCRUAL_START_PERIOD", raising=False)
    with pytest.raises(SystemExit, match="LEAVE_ACCRUAL_START_PERIOD"):
        leave_monthly_accrual.run()
    monkeypatch.setenv("LEAVE_ACCRUAL_START_PERIOD", "2026-12")
    leave_monthly_accrual.run()
    assert calls == [["accrue-due", "--from-period", "2026-12-31"]]


def test_year_end_stops_before_carrying_when_the_new_policy_is_refused(monkeypatch):
    monkeypatch.setattr(sched, "_year_end_carries_everything", lambda year, factory: True)

    def refused(year, factory):
        raise ValueError("The 2027 leave policy would expire or forfeit Earned Leave")

    monkeypatch.setattr(sched, "_ensure_new_year_policy", refused)
    monkeypatch.setattr(sched, "_leave_command", lambda *a, **k: pytest.fail("must not carry"))
    with pytest.raises(ValueError, match="forfeit"):
        sched.run_year_end(JobContext(now=datetime(2027, 1, 1, 0, 30, tzinfo=IST), should_stop=lambda: False))


# --- loop behaviour ------------------------------------------------------------------------------


def test_a_slow_job_never_overlaps_itself():
    clock = FakeClock(datetime(2026, 12, 9, 10, 0, tzinfo=IST))
    running, starts = [], []

    def slow(ctx):
        assert not running, "job started while already running"
        running.append(1)
        starts.append(clock.now)
        clock.advance(seconds=50)       # takes longer than its 15 s interval
        running.pop()
        if len(starts) == 3:
            scheduler.stop.set()
        return "ok"

    scheduler = _scheduler([Job("slow", Every(15), slow)], clock)
    scheduler.stop.wait = lambda timeout=None: clock.advance(seconds=timeout or 0)
    scheduler.run_forever()
    assert len(starts) == 3
    # Each run starts 15 s after the previous one finished, never back to back.
    assert [b - a for a, b in zip(starts, starts[1:])] == [timedelta(seconds=65)] * 2


def test_no_new_job_starts_after_shutdown_begins():
    clock = FakeClock(datetime(2026, 12, 9, 10, 0, tzinfo=IST))
    ran = []

    def first(ctx):
        ran.append("first")
        scheduler.request_stop(signal.SIGTERM)  # shutdown arrives while this job runs
        assert ctx.should_stop()
        return "ok"

    scheduler = _scheduler(
        [Job("first", Every(15), first), Job("second", Every(15), lambda ctx: ran.append("second") or "ok")],
        clock,
    )
    scheduler.run_forever()
    assert ran == ["first"]


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_sigint_and_sigterm_request_a_clean_stop(signum):
    scheduler = _scheduler([], FakeClock(datetime(2026, 12, 9, 10, 0, tzinfo=IST)))
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        scheduler.install_signal_handlers()
        signal.raise_signal(signum)      # no KeyboardInterrupt, no exit: just the stop flag
        assert scheduler.stop.is_set()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    scheduler.run_forever()              # returns at once once stopping


def test_outbox_job_stops_between_events(monkeypatch):
    from services.leave.outbox_service import OutboxOutcome

    calls = []
    stop = threading.Event()

    def fake_deliver(factory, limit):
        calls.append(limit)
        if len(calls) == 2:
            stop.set()
        return (OutboxOutcome(outbox_id=uuid.uuid4(), status="processed", attempt_count=1,
                              notification_count=1, email_status="skipped", last_error=None),)

    monkeypatch.setattr("workers.leave_outbox_worker.run", fake_deliver)
    summary = sched.run_outbox(JobContext(now=datetime.now(IST), should_stop=stop.is_set),
                               session_factory=object(), batch_limit=100)
    assert summary == "processed=2" and calls == [1, 1]


def test_a_failing_job_is_retried_later_and_does_not_stop_the_others(caplog):
    clock = FakeClock(datetime(2026, 12, 9, 10, 0, tzinfo=IST))
    ran = []

    def broken(ctx):
        raise RuntimeError("password=hunter2 for user ravi@example.com")

    scheduler = _scheduler(
        [Job("broken", Every(30), broken), Job("fine", Every(30), lambda ctx: ran.append(1) or "ok")], clock
    )
    caplog.set_level(logging.INFO, logger="nucleus.scheduler")
    assert scheduler.run_job(scheduler.jobs[0]) is False
    assert scheduler.jobs[0].next_due == clock.now + timedelta(seconds=900)
    assert scheduler.run_job(scheduler.jobs[1]) is True and ran == [1]
    text_ = caplog.text
    assert "job broken failed" in text_ and "RuntimeError" in text_
    assert "hunter2" not in text_ and "ravi@example.com" not in text_  # no database/exception detail


def test_a_job_locked_elsewhere_is_skipped(caplog):
    clock = FakeClock(datetime(2026, 12, 9, 10, 0, tzinfo=IST))
    ran = []
    scheduler = _scheduler([Job("accrual", MonthlyAt(time(2, 30)), lambda ctx: ran.append(1) or "ok")],
                           clock, lock=_never)
    caplog.set_level(logging.INFO, logger="nucleus.scheduler")
    assert scheduler.run_job(scheduler.jobs[0]) is False
    assert ran == [] and "already running in another process" in caplog.text


def test_calendar_jobs_do_not_run_when_the_scheduler_starts():
    clock = FakeClock(datetime(2026, 12, 9, 18, 0, tzinfo=IST))
    ran = []
    scheduler = _scheduler(
        [Job("approval-reminders", DailyAt(time(9, 0)), lambda c: ran.append("rem") or "ok"),
         Job("accrual", MonthlyAt(time(2, 30)), lambda c: ran.append("acc") or "ok")],
        clock,
    )
    scheduler.stop.wait = lambda timeout=None: scheduler.stop.set()  # one loop pass only
    scheduler.run_forever()
    assert ran == []


def test_api_process_starts_no_scheduler():
    main_source = (ROOT / "main.py").read_text(encoding="utf-8")
    for name in ("workers.scheduler", "leave_outbox_scheduler", "accrue-due", "Scheduler("):
        assert name not in main_source


# --- production Compose --------------------------------------------------------------------------


def test_compose_runs_exactly_one_scheduler_with_clean_shutdown():
    compose = yaml.safe_load((ROOT / "deploy" / "compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    scheduler = services["scheduler"]
    assert scheduler["command"] == ["python", "-m", "workers.scheduler"]
    assert scheduler["stop_signal"] == "SIGTERM" and scheduler["stop_grace_period"] == "60s"
    assert scheduler["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert scheduler["healthcheck"] == {"disable": True}
    assert "ports" not in scheduler and "deploy" not in scheduler and "scale" not in scheduler
    assert scheduler["image"] == services["api"]["image"]  # same backend image
    assert "command" not in services["api"]                 # the API runs no scheduler
    assert sum("workers." in " ".join(s.get("command") or []) for s in services.values()) == 1


# --- database: advisory lock and outbox recovery -----------------------------------------------------


@pytest.fixture
def outbox_engine(postgres_engine):
    with postgres_engine.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
        for model in (nc_leave_outbox, nc_notification):
            model.__table__.create(connection, checkfirst=True)
    return postgres_engine


def test_advisory_lock_blocks_a_second_runner(outbox_engine):
    with sched.job_lock("phase46-test", engine=outbox_engine) as first:
        assert first is True
        with sched.job_lock("phase46-test", engine=outbox_engine) as second:
            assert second is False
        with sched.job_lock("phase46-other", engine=outbox_engine) as other:
            assert other is True
    with sched.job_lock("phase46-test", engine=outbox_engine) as again:
        assert again is True  # released when the job ended


@pytest.fixture
def outbox_rows(outbox_engine):
    """Factory for committed outbox rows; deletes them (and their notifications) afterwards."""
    factory = sessionmaker(bind=outbox_engine)
    created_rows, created_users = [], []

    def make(*, status, minutes_ago, attempts, user=True):
        with factory() as session:
            payload = {"type_code": "EL", "quantity": "2.0000"}
            if user:
                person = nc_user(user_code=next(_CODES), accessLevel=1, status=1, deleted=False)
                session.add(person)
                session.flush()
                created_users.append(person.user_id)
                payload["user_id"] = str(person.user_id)
            moment = datetime.now(UTC) - timedelta(minutes=minutes_ago)
            row = nc_leave_outbox(event_type="leave_accrued", idempotency_key=f"phase46:{uuid.uuid4()}",
                                  payload=payload, status=status, attempt_count=attempts,
                                  last_attempt_at=moment, created_at=moment)
            session.add(row)
            session.commit()
            created_rows.append(row.outbox_id)
            return row.outbox_id

    yield factory, make
    with factory() as session:
        session.execute(delete(nc_notification).where(nc_notification.outbox_id.in_(created_rows)))
        session.execute(delete(nc_leave_outbox).where(nc_leave_outbox.outbox_id.in_(created_rows)))
        session.execute(delete(nc_user).where(nc_user.user_id.in_(created_users)))
        session.commit()


def _status(factory, outbox_id):
    with factory() as session:
        row = session.get(nc_leave_outbox, outbox_id)
        return row.status, row.attempt_count


def test_recovery_requeues_only_abandoned_events_within_the_retry_limit(outbox_rows):
    factory, make = outbox_rows
    with factory() as session:
        maximum, _ = _retry_limits(session)
    stuck = make(status="processing", minutes_ago=60, attempts=1)
    recent = make(status="processing", minutes_ago=1, attempts=1)
    failed = make(status="failed", minutes_ago=60, attempts=maximum)
    at_limit = make(status="processing", minutes_ago=60, attempts=maximum)
    busy = make(status="processing", minutes_ago=60, attempts=1)

    # A delivery in progress holds the row lock: recovery must not wait for it or touch it.
    holder = factory()
    holder.execute(select(nc_leave_outbox).where(nc_leave_outbox.outbox_id == busy).with_for_update())
    try:
        result = recover_stale_outbox(factory, stale_after=timedelta(minutes=15), limit=500)
    finally:
        holder.rollback()
        holder.close()

    assert stuck in result.requeued
    assert not {recent, failed, at_limit, busy} & set(result.requeued)
    assert result.at_limit >= 1
    assert _status(factory, stuck) == ("pending", 1)       # attempt count kept
    assert _status(factory, recent) == ("processing", 1)
    assert _status(factory, failed) == ("failed", maximum)
    assert _status(factory, at_limit) == ("processing", maximum)
    assert _status(factory, busy) == ("processing", 1)

    # Running again changes nothing for these rows (idempotent).
    again = recover_stale_outbox(factory, stale_after=timedelta(minutes=15), limit=500)
    assert not {stuck, recent, failed, at_limit} & set(again.requeued)


def test_recovery_stops_between_events_on_shutdown(outbox_rows):
    factory, make = outbox_rows
    first = make(status="processing", minutes_ago=90, attempts=1)
    second = make(status="processing", minutes_ago=80, attempts=1)
    stop = threading.Event()
    stop.set()
    result = recover_stale_outbox(factory, stale_after=timedelta(minutes=15), limit=500, should_stop=stop.is_set)
    assert result.requeued == ()
    assert _status(factory, first)[0] == _status(factory, second)[0] == "processing"


def test_recovered_event_is_delivered_exactly_once(outbox_rows):
    from services.leave.outbox_service import claim_next, deliver_claimed

    factory, make = outbox_rows
    stuck = make(status="processing", minutes_ago=60, attempts=1)
    assert stuck in recover_stale_outbox(factory, stale_after=timedelta(minutes=15), limit=500).requeued

    # Deliver this event (claim + deliver, as the worker does), then pretend the process
    # died after delivery but before anyone noticed, and recover/deliver again.
    with factory() as session:
        row = session.get(nc_leave_outbox, stuck)
        row.status = "processing"
        row.attempt_count += 1
        session.commit()
    with factory() as session:
        deliver_claimed(session, stuck)
        session.commit()
    with factory() as session:
        row = session.get(nc_leave_outbox, stuck)
        assert row.status == "processed"
        row.status = "processing"                       # simulate a crash-like state
        row.last_attempt_at = datetime.now(UTC) - timedelta(hours=1)
        session.commit()
    assert stuck in recover_stale_outbox(factory, stale_after=timedelta(minutes=15), limit=500).requeued
    with factory() as session:
        row = session.get(nc_leave_outbox, stuck)
        row.status = "processing"
        session.commit()
    with factory() as session:
        deliver_claimed(session, stuck)
        session.commit()
    with factory() as session:
        count = session.scalar(select(text("count(*)")).select_from(nc_notification).where(
            nc_notification.outbox_id == stuck))
    assert count == 1                                    # no duplicate notification
