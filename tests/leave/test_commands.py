"""Argument wiring for the scheduled leave commands.

Invalid arguments raise before the session factory is called. These tests
do not open a database connection. Employee commands are checked here with
stand-in sessions; committed rows are proved in ``test_command_transactions``.
"""

import logging
import uuid
from pathlib import Path
from datetime import date
from types import SimpleNamespace

import pytest

from services.leave.commands import (
    EmployeeBatchError,
    due_accrual_periods,
    execute_command,
    main,
    previous_completed_month_end,
)
from workers.leave_outbox_worker import run as run_outbox_events


class _Session:
    def __init__(self, *, fail_commit: bool = False, fail_rollback: bool = False) -> None:
        self.fail_commit = fail_commit
        self.fail_rollback = fail_rollback
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self.events: list[str] = []

    def commit(self) -> None:
        if self.fail_commit:
            raise RuntimeError("commit failed")
        self.events.append("commit")
        self.committed = True

    def rollback(self) -> None:
        self.events.append("rollback")
        self.rolled_back = True
        if self.fail_rollback:
            raise RuntimeError("rollback failed")

    def close(self) -> None:
        self.closed = True


def _factory(sessions: list[_Session]):
    def factory():
        session = _Session()
        sessions.append(session)
        return session

    return factory


def _employees(*job_codes: uuid.UUID):
    def listed(session):
        return [SimpleNamespace(job_code=job_code) for job_code in job_codes]

    return listed


def _refuse():
    raise AssertionError("scheduled command opened a database")


def _stderr(capsys) -> str:
    captured = capsys.readouterr()
    assert "://" not in captured.err
    return captured.err


def test_upfront_commits_each_employee_without_crediting(monkeypatch):
    first = uuid.uuid4()
    second = uuid.uuid4()
    sessions: list[_Session] = []

    def allocate(*args, **kwargs):
        raise AssertionError("upfront credited leave")

    monkeypatch.setattr("services.leave.commands._active_employees", _employees(first, second))
    monkeypatch.setattr("services.leave.commands.allocate_upfront", allocate)
    message = execute_command(
        ["upfront", "--year", "2026"],
        session_factory=_factory(sessions),
    )

    assert message == "upfront 2026"
    assert len(sessions) == 3
    assert sessions[0].committed is False
    assert sessions[0].rolled_back is True
    assert sessions[0].closed is True
    assert sessions[1].events == ["commit"]
    assert sessions[2].events == ["commit"]
    assert sessions[1].rolled_back is False
    assert sessions[2].rolled_back is False
    assert all(session.closed for session in sessions)


def test_upfront_rejects_a_year_before_opening_a_session():
    with pytest.raises(ValueError, match="2000 to 9999"):
        execute_command(["upfront", "--year", "1999"], session_factory=_refuse)
    with pytest.raises(ValueError, match="2000 to 9999"):
        execute_command(["upfront", "--year", "10000"], session_factory=_refuse)
    with pytest.raises(SystemExit) as caught:
        execute_command(["upfront"], session_factory=_refuse)
    assert caught.value.code == 2


def test_accrual_accepts_month_end_including_leap_day(monkeypatch):
    job_code = uuid.uuid4()
    seen = []
    sessions: list[_Session] = []

    def accrue(session, requested, period, *, as_of):
        session.events.append("EL")
        seen.append((requested, period, as_of))

    monkeypatch.setattr("services.leave.commands._active_employees", _employees(job_code))
    monkeypatch.setattr("services.leave.commands.accrue_month", accrue)
    for value in ("2023-02-28", "2024-02-29", "2026-04-30", "2026-12-31"):
        message = execute_command(
            ["accrue", "--period", value],
            session_factory=_factory(sessions),
        )
        assert message == f"accrue {value}"

    assert [item[1] for item in seen] == [
        date(2023, 2, 28),
        date(2024, 2, 29),
        date(2026, 4, 30),
        date(2026, 12, 31),
    ]
    assert {item[0] for item in seen} == {job_code}
    assert all(type(item[2]) is date for item in seen)
    employee_sessions = [session for session in sessions if session.committed]
    assert [session.events for session in employee_sessions] == [["EL", "commit"]] * 4
    assert all(session.closed for session in sessions)


def test_accrue_due_credits_every_month_since_version_one(monkeypatch):
    job_code = uuid.uuid4()
    seen = []
    sessions: list[_Session] = []

    def accrue(session, requested, period, *, as_of):
        session.events.append("EL")
        seen.append((requested, period, as_of))

    monkeypatch.setattr("services.leave.commands._active_employees", _employees(job_code))
    monkeypatch.setattr("services.leave.commands.accrue_month", accrue)
    message = execute_command(
        ["accrue-due", "--as-of", "2026-05-15"],
        session_factory=_factory(sessions),
    )

    periods = (
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
        date(2026, 4, 30),
    )
    assert message == "accrue-due 2026-01-31..2026-04-30"
    assert seen == [(job_code, period, date(2026, 5, 15)) for period in periods]
    assert date(2026, 5, 31) not in [item[1] for item in seen]
    assert [session.events for session in sessions if session.committed] == [
        ["EL", "EL", "EL", "EL", "commit"]
    ]


def test_accrue_due_before_version_one_opens_no_session():
    message = execute_command(
        ["accrue-due", "--as-of", "2026-01-31"],
        session_factory=_refuse,
    )
    assert message == "accrue-due none"


def test_accrue_due_repeats_the_same_months(monkeypatch):
    job_code = uuid.uuid4()
    seen = []

    def accrue(session, requested, period, *, as_of):
        session.events.append("EL")
        seen.append(period)

    monkeypatch.setattr("services.leave.commands._active_employees", _employees(job_code))
    monkeypatch.setattr("services.leave.commands.accrue_month", accrue)
    factory_sessions: list[_Session] = []
    for _ in range(2):
        execute_command(
            ["accrue-due", "--as-of", "2026-03-01"],
            session_factory=_factory(factory_sessions),
        )

    assert seen == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 1, 31),
        date(2026, 2, 28),
    ]


def test_accrue_due_failure_on_a_later_month_rolls_that_employee_back(monkeypatch):
    first = uuid.uuid4()
    second = uuid.uuid4()
    sessions: list[_Session] = []

    def accrue(session, requested, period, *, as_of):
        session.events.append(period.isoformat())
        if requested == first and period == date(2026, 2, 28):
            raise RuntimeError("month failed")

    monkeypatch.setattr(
        "services.leave.commands._active_employees", _employees(first, second)
    )
    monkeypatch.setattr("services.leave.commands.accrue_month", accrue)
    with pytest.raises(EmployeeBatchError) as caught:
        execute_command(
            ["accrue-due", "--as-of", "2026-04-01"],
            session_factory=_factory(sessions),
        )

    assert [item.job_code for item in caught.value.failures] == [first]
    employee_sessions = sessions[1:]
    assert employee_sessions[0].committed is False
    assert employee_sessions[0].rolled_back is True
    assert employee_sessions[1].events == [
        "2026-01-31",
        "2026-02-28",
        "2026-03-31",
        "commit",
    ]


def test_previous_completed_month_is_stable_for_the_whole_month():
    assert previous_completed_month_end(date(2024, 3, 1)) == date(2024, 2, 29)
    assert previous_completed_month_end(date(2026, 3, 31)) == date(2026, 2, 28)
    assert previous_completed_month_end(date(2026, 1, 15)) == date(2025, 12, 31)
    assert previous_completed_month_end(date(2026, 4, 1)) == previous_completed_month_end(
        date(2026, 4, 30)
    )


def test_due_periods_stop_at_the_last_completed_month():
    assert due_accrual_periods(date(2026, 1, 15)) == ()
    assert due_accrual_periods(date(2026, 2, 1)) == (date(2026, 1, 31),)
    assert due_accrual_periods(date(2028, 3, 1))[-1] == date(2028, 2, 29)
    march = due_accrual_periods(date(2026, 3, 31))
    assert march == due_accrual_periods(date(2026, 3, 1))
    assert march[-1] == date(2026, 2, 28)
    assert date(2026, 3, 31) not in march


def test_accrue_due_rejects_a_month_before_the_leave_range():
    with pytest.raises(ValueError, match="2000 to 9999"):
        execute_command(["accrue-due", "--as-of", "2000-01-01"], session_factory=_refuse)


def test_api_module_does_not_start_monthly_accrual():
    source = (Path(__file__).resolve().parents[2] / "main.py").read_text(encoding="utf-8")
    assert "leave_monthly_accrual" not in source
    assert "accrue-due" not in source


def test_accrual_rejects_a_period_that_is_not_month_end(capsys):
    for value in ("2024-02-28", "2023-02-27", "2026-11-18", "2026-04-15"):
        with pytest.raises(SystemExit) as caught:
            execute_command(
                ["accrue", "--period", value],
                session_factory=_refuse,
            )
        assert caught.value.code == 2
        assert "last day" in _stderr(capsys)


def test_accrual_rejects_an_impossible_date(capsys):
    for value in ("2023-02-29", "2024-02-30", "2026-04-31", "2026-13-01"):
        with pytest.raises(SystemExit) as caught:
            execute_command(
                ["accrue", "--period", value],
                session_factory=_refuse,
            )
        assert caught.value.code == 2
        assert "last day" in _stderr(capsys)


def test_accrual_rejects_a_year_outside_the_leave_range(capsys):
    with pytest.raises(SystemExit) as caught:
        execute_command(
            ["accrue", "--period", "1999-02-28"],
            session_factory=_refuse,
        )
    assert caught.value.code == 2
    assert "2000 to 9999" in _stderr(capsys)


def test_year_end_commits_every_type_for_one_employee_together(monkeypatch):
    job_code = uuid.uuid4()
    sessions: list[_Session] = []
    seen = []

    def close(session, *, job_code, type_code, leave_year):
        session.events.append(type_code)
        seen.append((job_code, type_code, leave_year))

    monkeypatch.setattr("services.leave.commands._active_employees", _employees(job_code))
    monkeypatch.setattr("services.leave.commands.process_year_end", close)
    message = execute_command(
        ["year-end", "--year", "2026"],
        session_factory=_factory(sessions),
    )

    assert message == "year-end 2026"
    assert seen == [(job_code, "EL", 2026)]
    assert len(sessions) == 2
    assert sessions[0].committed is False
    assert sessions[0].closed is True
    assert sessions[1].events == ["EL", "commit"]
    assert sessions[1].rolled_back is False
    assert sessions[1].closed is True


def test_year_end_rejects_a_year_that_cannot_open_the_next_snapshot():
    with pytest.raises(ValueError, match="2000 to 9998"):
        execute_command(["year-end", "--year", "9999"], session_factory=_refuse)
    with pytest.raises(ValueError, match="2000 to 9998"):
        execute_command(["year-end", "--year", "1999"], session_factory=_refuse)
    with pytest.raises(SystemExit, match="2000 to 9998"):
        main(["year-end", "--year", "9999"])


def _fail_on(failing: set[uuid.UUID]):
    def accrue(session, job_code, accrual_period, *, as_of):
        session.events.append("EL")
        if job_code in failing:
            raise RuntimeError("forced employee failure")

    return accrue


def _run_batch(monkeypatch, job_codes: tuple[uuid.UUID, ...], failing: set[uuid.UUID]):
    sessions: list[_Session] = []
    monkeypatch.setattr("services.leave.commands._active_employees", _employees(*job_codes))
    monkeypatch.setattr("services.leave.commands.accrue_month", _fail_on(failing))
    with pytest.raises(EmployeeBatchError) as caught:
        execute_command(
            ["accrue", "--period", "2026-01-31"],
            session_factory=_factory(sessions),
        )
    return sessions, caught.value


def test_first_employee_failure_still_commits_later_employees(monkeypatch):
    first, middle, last = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sessions, error = _run_batch(monkeypatch, (first, middle, last), {first})

    assert [item.job_code for item in error.failures] == [first]
    assert "forced employee failure" in error.failures[0].error
    assert [session.events for session in sessions[1:]] == [
        ["EL", "rollback"],
        ["EL", "commit"],
        ["EL", "commit"],
    ]
    assert all(session.closed for session in sessions)


def test_middle_employee_failure_keeps_earlier_and_later_commits(monkeypatch):
    first, middle, last = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sessions, error = _run_batch(monkeypatch, (first, middle, last), {middle})

    assert [item.job_code for item in error.failures] == [middle]
    assert [session.events for session in sessions[1:]] == [
        ["EL", "commit"],
        ["EL", "rollback"],
        ["EL", "commit"],
    ]
    assert sessions[1].rolled_back is False
    assert sessions[2].committed is False
    assert all(session.closed for session in sessions)


def test_last_employee_failure_keeps_earlier_commits(monkeypatch):
    first, middle, last = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sessions, error = _run_batch(monkeypatch, (first, middle, last), {last})

    assert [item.job_code for item in error.failures] == [last]
    assert [session.committed for session in sessions[1:]] == [True, True, False]
    assert sessions[3].events == ["EL", "rollback"]
    assert all(session.closed for session in sessions)


def test_all_employees_fail_and_every_session_closes(monkeypatch):
    job_codes = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    sessions, error = _run_batch(monkeypatch, job_codes, set(job_codes))

    assert [item.job_code for item in error.failures] == list(job_codes)
    assert [session.events for session in sessions[1:]] == [["EL", "rollback"]] * 3
    assert all(session.committed is False and session.closed for session in sessions)


def test_commit_failure_rolls_back_that_employee_and_continues(monkeypatch, caplog):
    first, middle, last = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sessions: list[_Session] = []

    def factory():
        session = _Session(fail_commit=len(sessions) == 2, fail_rollback=len(sessions) == 2)
        sessions.append(session)
        return session

    monkeypatch.setattr(
        "services.leave.commands._active_employees",
        _employees(first, middle, last),
    )
    monkeypatch.setattr(
        "services.leave.commands.accrue_month",
        lambda session, job_code, accrual_period, *, as_of: session.events.append("EL"),
    )
    with caplog.at_level(logging.WARNING, logger="nucleus.leave.commands"):
        with pytest.raises(EmployeeBatchError) as caught:
            execute_command(
                ["accrue", "--period", "2026-01-31"],
                session_factory=factory,
            )

    assert [item.job_code for item in caught.value.failures] == [middle]
    assert caught.value.failures[0].error == "RuntimeError: commit failed"
    assert "rollback failed" not in str(caught.value)
    assert "employee session rollback failed" in caplog.text
    assert [session.events for session in sessions[1:]] == [
        ["EL", "commit"],
        ["EL", "rollback"],
        ["EL", "commit"],
    ]
    assert all(session.closed for session in sessions)


def test_batch_failure_exits_non_zero_without_sensitive_details(monkeypatch, capsys, caplog):
    emailed = uuid.uuid4()
    connected = uuid.uuid4()
    sessions: list[_Session] = []

    def listed(session):
        return [
            SimpleNamespace(job_code=emailed, first_name="Secret Name", emailID="person@example.com"),
            SimpleNamespace(job_code=connected, first_name="Secret Name", emailID="person@example.com"),
        ]

    def accrue(session, requested, accrual_period, *, as_of):
        if requested == emailed:
            raise RuntimeError("notify person@example.com")
        raise RuntimeError("postgresql://user:secret-pass@localhost/db")

    monkeypatch.setattr("services.leave.commands._application_session", _factory(sessions))
    monkeypatch.setattr("services.leave.commands._active_employees", listed)
    monkeypatch.setattr("services.leave.commands.accrue_month", accrue)
    with caplog.at_level(logging.WARNING, logger="nucleus.leave.commands"):
        with pytest.raises(SystemExit) as caught:
            main(["accrue", "--period", "2026-01-31"])

    assert caught.value.code == 1
    captured = capsys.readouterr()
    report = captured.err + caplog.text
    assert str(emailed) in report
    assert str(connected) in report
    assert "[redacted]" in report
    assert "Secret Name" not in report
    assert "person@example.com" not in report
    assert "secret-pass" not in report
    assert "://" not in report
    assert captured.out == ""
    assert all(session.closed for session in sessions)


def _refuse_employee_work(*args, **kwargs):
    raise AssertionError("processed an employee")


def test_empty_employee_set_closes_the_read_session(monkeypatch):
    sessions: list[_Session] = []
    monkeypatch.setattr("services.leave.commands._active_employees", _employees())
    monkeypatch.setattr("services.leave.commands.allocate_upfront", _refuse_employee_work)
    monkeypatch.setattr("services.leave.commands.accrue_month", _refuse_employee_work)
    monkeypatch.setattr("services.leave.commands.process_year_end", _refuse_employee_work)
    for argv, message in (
        (["upfront", "--year", "2026"], "upfront 2026"),
        (["accrue", "--period", "2026-02-28"], "accrue 2026-02-28"),
        (["year-end", "--year", "2026"], "year-end 2026"),
    ):
        before = len(sessions)
        assert execute_command(argv, session_factory=_factory(sessions)) == message
        opened = sessions[before:]
        assert len(opened) == 1
        assert opened[0].committed is False
        assert opened[0].rolled_back is True
        assert opened[0].closed is True


def test_outbox_limit_is_rejected_before_a_session(capsys):
    for value in ("0", "-1", "many"):
        with pytest.raises(SystemExit) as caught:
            execute_command(
                ["outbox-worker", "--limit", value],
                session_factory=_refuse,
            )
        assert caught.value.code == 2
        assert "positive integer" in _stderr(capsys)


def test_outbox_worker_keeps_one_transaction_per_event(monkeypatch):
    sessions = []

    def factory():
        session = _Session()
        sessions.append(session)
        return session

    outbox_id = uuid.uuid4()
    claims = {"count": 0}

    def claim(session, now=None):
        claims["count"] += 1
        if claims["count"] == 1:
            return outbox_id
        return None

    monkeypatch.setattr("workers.leave_outbox_worker.claim_next", claim)
    monkeypatch.setattr(
        "workers.leave_outbox_worker.deliver_claimed",
        lambda session, outbox_id, now=None, email_sender=None: "delivered",
    )
    message = execute_command(
        ["outbox-worker", "--limit", "5"],
        session_factory=factory,
    )

    assert message == "outbox-worker delivered 1"
    assert len(sessions) == 3
    assert sessions[0].committed is True
    assert sessions[1].committed is True
    assert sessions[2].rolled_back is True
    assert all(session.closed for session in sessions)


def test_outbox_delivery_failure_rolls_back_that_session(monkeypatch):
    sessions = []

    def factory():
        session = _Session()
        sessions.append(session)
        return session

    monkeypatch.setattr(
        "workers.leave_outbox_worker.claim_next",
        lambda session, now=None: uuid.uuid4(),
    )

    def deliver(session, outbox_id, now=None, email_sender=None):
        raise RuntimeError("forced delivery error")

    monkeypatch.setattr("workers.leave_outbox_worker.deliver_claimed", deliver)
    with pytest.raises(RuntimeError, match="forced delivery error"):
        execute_command(["outbox-worker", "--limit", "1"], session_factory=factory)

    assert len(sessions) == 2
    assert sessions[0].committed is True
    assert sessions[0].rolled_back is False
    assert sessions[1].committed is False
    assert sessions[1].rolled_back is True
    assert all(session.closed for session in sessions)


def test_requeue_invokes_the_existing_operation_and_commits(monkeypatch):
    session = _Session()
    outbox_id = uuid.uuid4()
    seen = {}

    def requeue(bound, requested):
        seen["session"] = bound
        seen["outbox_id"] = requested
        return requested

    monkeypatch.setattr("services.leave.commands.requeue_outbox", requeue)
    message = execute_command(
        ["requeue-outbox", "--outbox-id", str(outbox_id)],
        session_factory=lambda: session,
    )

    assert message == f"requeue-outbox {outbox_id}"
    assert seen == {"session": session, "outbox_id": outbox_id}
    assert session.committed is True
    assert session.closed is True


def test_notice_dates_are_rejected_before_a_session():
    for argv in (
        ["expiry-notices", "--on", "2026-02-31"],
        ["expiry-notices", "--on", "1999-12-01"],
        ["approval-reminders", "--on", "9999-13-01"],
        ["approval-reminders", "--on", "not-a-date"],
    ):
        with pytest.raises(SystemExit):
            execute_command(argv, session_factory=_refuse)


def test_leap_day_is_a_valid_notice_date(monkeypatch):
    seen = {}
    sessions: list[_Session] = []

    def planned(session, on):
        seen["on"] = on
        return ()

    monkeypatch.setattr("services.leave.commands.plan_expiry_notices", planned)
    message = execute_command(
        ["expiry-notices", "--on", "2024-02-29"],
        session_factory=_factory(sessions),
    )

    assert message == "expiry-notices 2024-02-29"
    assert seen["on"] == date(2024, 2, 29)
    assert len(sessions) == 1
    assert sessions[0].committed is False
    assert sessions[0].rolled_back is True
    assert sessions[0].closed is True


def test_notice_failure_commits_the_other_notice_and_redacts(monkeypatch):
    from services.leave.notice_service import ExpiryNotice

    first = ExpiryNotice(uuid.uuid4(), "CL", 2026, date(2026, 12, 1))
    second = ExpiryNotice(uuid.uuid4(), "SL", 2026, date(2026, 12, 1))
    sessions: list[_Session] = []

    def insert(session, notice):
        session.events.append(notice.type_code)
        if notice.type_code == "SL":
            raise RuntimeError("notify person@example.com")

    monkeypatch.setattr(
        "services.leave.commands.plan_expiry_notices",
        lambda session, on: (first, second),
    )
    monkeypatch.setattr("services.leave.commands.insert_expiry_notice", insert)
    with pytest.raises(EmployeeBatchError) as caught:
        execute_command(
            ["expiry-notices", "--on", "2026-12-01"],
            session_factory=_factory(sessions),
        )

    assert caught.value.subject == "notice"
    assert "failed for 1 notice" in str(caught.value)
    assert caught.value.failures[0].job_code == second.job_code
    assert caught.value.failures[0].error == "RuntimeError: notify [redacted]"
    assert [session.events for session in sessions] == [
        ["rollback"],
        ["CL", "commit"],
        ["SL", "rollback"],
    ]
    assert all(session.closed for session in sessions)


def test_empty_notice_plan_does_not_insert(monkeypatch):
    sessions: list[_Session] = []

    def refuse_insert(*args, **kwargs):
        raise AssertionError("inserted a notice")

    monkeypatch.setattr("services.leave.commands.plan_expiry_notices", lambda session, on: ())
    monkeypatch.setattr(
        "services.leave.commands.plan_approval_reminders",
        lambda session, on, at=None: (),
    )
    monkeypatch.setattr("services.leave.commands.insert_expiry_notice", refuse_insert)
    monkeypatch.setattr("services.leave.commands.insert_approval_reminder", refuse_insert)
    assert (
        execute_command(
            ["expiry-notices", "--on", "2026-12-02"],
            session_factory=_factory(sessions),
        )
        == "expiry-notices 2026-12-02"
    )
    assert (
        execute_command(
            ["approval-reminders", "--on", "2026-11-08"],
            session_factory=_factory(sessions),
        )
        == "approval-reminders 2026-11-08"
    )
    assert len(sessions) == 2
    assert all(session.committed is False and session.closed for session in sessions)


def test_requeue_rejects_an_invalid_identifier(capsys):
    with pytest.raises(SystemExit) as caught:
        execute_command(
            ["requeue-outbox", "--outbox-id", "not-a-uuid"],
            session_factory=_refuse,
        )
    assert caught.value.code == 2
    assert "outbox-id" in _stderr(capsys)


def test_employee_list_failure_closes_the_read_session(monkeypatch):
    sessions: list[_Session] = []

    def listed(session):
        raise RuntimeError("employee list failed")

    monkeypatch.setattr("services.leave.commands._active_employees", listed)
    with pytest.raises(RuntimeError, match="employee list failed"):
        execute_command(["accrue", "--period", "2026-02-28"], session_factory=_factory(sessions))

    assert len(sessions) == 1
    assert sessions[0].committed is False
    assert sessions[0].rolled_back is True
    assert sessions[0].closed is True


def test_worker_entry_still_rejects_a_non_positive_limit():
    with pytest.raises(ValueError, match="positive integer"):
        run_outbox_events(lambda: None, limit=0)
