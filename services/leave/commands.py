"""Operator commands for allocation, year-end, outbox delivery, and bootstrap.

Business rules stay in the leave services. ``run_upfront``, ``run_accrue``,
``run_year_end``, ``run_outbox_worker``, and ``requeue_outbox`` use the
session they are given and do not commit or roll it back. A process that
owns the transaction commits after the call returns. The outbox worker
command on this session delivers every currently due event; the worker
module commits one event at a time when it is given a session factory.

``bootstrap_hr_reviewer`` inserts the first HR reviewer in the caller's
transaction and does not commit. ``run_bootstrap_command`` is the one-time
operator path. It runs only when ``LEAVE_HR_BOOTSTRAP_CONFIRM`` is exactly
``yes``. It then prints the database name from ``DATABASE_URL`` and
continues only when ``--confirm-database`` is that same name. The session
opens after both checks. The log records the user id, the OS user, and
the timestamp. It does not record the confirmation value, the database
URL, or credentials.

Scheduled commands validate their arguments before ``execute_command``
asks for a session. Upfront allocation, monthly accrual, and year-end
then commit one transaction per employee. Every leave type for that
employee stays in the same transaction. A failure rolls back that
employee, and the command continues with the next employee. When every
employee has been attempted, the failures are reported by employee id
and the command exits non-zero. The report does not include names,
email addresses, or connection strings.

``expiry-notices`` and ``approval-reminders`` commit one transaction per
outbox insert and do not change balances or requests. A failure rolls
back that insert only. When the current policy leaves the matching
interval null, or leaves the expiry array empty, the command inserts
nothing and exits zero. ``outbox-worker`` keeps one transaction per
event through ``workers.leave_outbox_worker`` and does not pass an
email sender. No mail host, port, credential, or from-address is read.
Email stays skipped until a real sender is supplied to the worker.

This module does not install cron, Windows Task Scheduler, or any other
scheduler. An operator can point an external scheduler at the commands
below. ``--on`` is required; the module does not assume today's date.
This module is not mounted on the FastAPI application.

The operator environment is ``DATABASE_URL``. Bootstrap also requires
``LEAVE_HR_BOOTSTRAP_CONFIRM`` to be exactly ``yes`` and
``--confirm-database`` to equal the database name in that URL. Tests
use ``TEST_DATABASE_URL`` and never this command's application session.

Examples, with the process environment already pointing ``DATABASE_URL``
at the intended database::

    python -m services.leave.commands upfront --year 2026
    python -m services.leave.commands accrue --period 2026-02-28
    python -m services.leave.commands accrue --period 2024-02-29
    python -m services.leave.commands year-end --year 2026
    python -m services.leave.commands expiry-notices --on 2026-12-01
    python -m services.leave.commands approval-reminders --on 2026-11-08
    python -m services.leave.commands outbox-worker --limit 50
    python -m services.leave.commands requeue-outbox --outbox-id <uuid>
    LEAVE_HR_BOOTSTRAP_CONFIRM=yes python -m services.leave.commands bootstrap-hr-reviewer --user-id <uuid> --confirm-database <database-name>

``--year`` for upfront is an integer from 2000 through 9999. ``--year``
for year-end is an integer from 2000 through 9998, because the next-year
snapshot must still fit. ``--period`` is the last calendar day of the
month, including 29 February in a leap year. ``--on`` is a real
``YYYY-MM-DD`` whose year is from 2000 through 9999. ``--limit`` is
optional and, when present, is a positive integer.
"""

import argparse
import calendar
import getpass
import logging
import os
import re
import sys
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_hr_reviewer
from models.user import nc_user
from services.leave.accrual_service import (
    AccrualOutcome,
    accrue_month,
    allocate_upfront,
)
from services.leave.notice_service import (
    NoticeError,
    insert_approval_reminder,
    insert_expiry_notice,
    plan_approval_reminders,
    plan_expiry_notices,
)
from services.leave.outbox_service import (
    EmailSender,
    OutboxOutcome,
    OutboxRecord,
    process_next,
)
from services.leave.outbox_service import requeue_outbox as _requeue_outbox
from services.leave.quantities import MAX_LEAVE_YEAR, MIN_LEAVE_YEAR
from services.leave.year_end_service import YearEndOutcome, process_year_end

_UPFRONT_TYPES = ("CL", "SL")
_BOOTSTRAP_CONFIRM = "LEAVE_HR_BOOTSTRAP_CONFIRM"
_BOOTSTRAP_LOGGER = logging.getLogger("nucleus.leave.bootstrap")
_COMMAND_LOGGER = logging.getLogger("nucleus.leave.commands")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class BootstrapError(Exception):
    """The one-time HR reviewer bootstrap was refused."""


@dataclass(frozen=True)
class EmployeeFailure:
    """One employee whose command transaction rolled back."""

    job_code: uuid.UUID
    error: str


class EmployeeBatchError(Exception):
    """One or more items failed after every item was attempted."""

    def __init__(
        self,
        command: str,
        failures: tuple[EmployeeFailure, ...],
        *,
        subject: str = "employee",
    ):
        self.command = command
        self.failures = failures
        self.subject = subject
        count = len(failures)
        noun = subject if count == 1 else f"{subject}s"
        lines = [f"{command} failed for {count} {noun}"]
        lines.extend(f"{failure.job_code}: {failure.error}" for failure in failures)
        super().__init__("\n".join(lines))


def run_upfront(session: Session, leave_year: int) -> tuple[AccrualOutcome, ...]:
    """Allocate CL and SL for every active employee in ``leave_year``.

    Employees whose joining date is null are skipped. A second call finds
    the same idempotency keys and does not post again.
    """

    if type(leave_year) is not int or leave_year < MIN_LEAVE_YEAR or leave_year > MAX_LEAVE_YEAR:
        raise ValueError(
            f"leave_year must be an integer from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )
    outcomes: list[AccrualOutcome] = []
    for employee in _active_employees(session):
        outcomes.extend(_upfront_employee(session, employee.job_code, leave_year))
    return tuple(outcomes)


def _upfront_employee(
    session: Session,
    job_code: uuid.UUID,
    leave_year: int,
) -> tuple[AccrualOutcome, ...]:
    """Allocate CL and SL for one employee without committing."""

    return tuple(
        allocate_upfront(session, job_code, leave_year, type_code)
        for type_code in _UPFRONT_TYPES
    )


def run_accrue(
    session: Session,
    accrual_period: date,
    *,
    as_of: date | None = None,
) -> tuple[AccrualOutcome, ...]:
    """Accrue earned leave for one month-end across every active employee.

    ``accrual_period`` is that month's last day. ``as_of`` defaults to today
    so a month that has not ended is skipped. A second call does not post
    again.
    """

    if type(accrual_period) is not date:
        raise ValueError("accrual_period must be a date")
    last_day = calendar.monthrange(accrual_period.year, accrual_period.month)[1]
    if accrual_period.day != last_day:
        raise ValueError("accrual period must be the last day of the month")
    today = date.today() if as_of is None else as_of
    if type(today) is not date:
        raise ValueError("as_of must be a date")
    outcomes = [
        _accrue_employee(session, employee.job_code, accrual_period, today)
        for employee in _active_employees(session)
    ]
    return tuple(outcomes)


def _accrue_employee(
    session: Session,
    job_code: uuid.UUID,
    accrual_period: date,
    as_of: date,
) -> AccrualOutcome:
    """Accrue one month for one employee without committing."""

    return accrue_month(session, job_code, accrual_period, as_of=as_of)


def run_year_end(session: Session, leave_year: int) -> tuple[YearEndOutcome, ...]:
    """Close one leave year for every active employee and leave type.

    Each call to ``process_year_end`` is one employee and one type, and this
    function does not commit. The operator command commits every type for
    one employee together. A missing snapshot is an absent outcome. A second
    call finds the same idempotency keys and does not post again.
    """

    _require_year(leave_year)
    outcomes: list[YearEndOutcome] = []
    for employee in _active_employees(session):
        outcomes.extend(_year_end_employee(session, employee.job_code, leave_year))
    return tuple(outcomes)


def _year_end_employee(
    session: Session,
    job_code: uuid.UUID,
    leave_year: int,
) -> tuple[YearEndOutcome, ...]:
    """Close every leave type for one employee without committing."""

    return tuple(
        process_year_end(
            session,
            job_code=job_code,
            type_code=type_code,
            leave_year=leave_year,
        )
        for type_code in ("CL", "SL", "EL")
    )


def run_outbox_worker(
    session: Session,
    *,
    now: datetime | None = None,
    limit: int | None = None,
    email_sender: EmailSender | None = None,
) -> tuple[OutboxOutcome, ...]:
    """Deliver due outbox events on the caller session.

    Each event is claimed and delivered before the next one starts. This
    function does not commit. A caller that must keep one event's failure
    from rolling back another event commits through
    ``workers.leave_outbox_worker.run``.
    """

    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit must be a positive integer")
    outcomes: list[OutboxOutcome] = []
    while limit is None or len(outcomes) < limit:
        outcome = process_next(session, now=now, email_sender=email_sender)
        if outcome is None:
            break
        outcomes.append(outcome)
    return tuple(outcomes)


def requeue_outbox(session: Session, outbox_id: uuid.UUID) -> OutboxRecord:
    """Return one named processing or failed event to pending.

    The leave transaction that created the event is not modified.
    """

    return _requeue_outbox(session, outbox_id)


def bootstrap_hr_reviewer(session: Session, user_id: uuid.UUID) -> uuid.UUID:
    """Insert the first active HR reviewer.

    ``LEAVE_HR_BOOTSTRAP_CONFIRM`` must be exactly ``yes``. Any existing
    reviewer row, active or inactive, refuses the call and is left unchanged.
    The user must exist and ``deleted`` must be false. ``accessLevel`` is
    not read. ``created_by`` is null because no reviewer exists yet.

    The insert is one savepoint. This function does not commit or roll back
    the caller's transaction.
    """

    _require_bootstrap_confirm()
    user_id = _user_id(user_id)
    try:
        with session.begin_nested():
            _lock_reviewer_table(session)
            rows = list(
                session.scalars(
                    select(nc_leave_hr_reviewer)
                    .order_by(nc_leave_hr_reviewer.user_id)
                    .execution_options(populate_existing=True)
                    .with_for_update()
                ).all()
            )
            if rows:
                raise BootstrapError("HR reviewer bootstrap already completed")
            user = session.get(nc_user, user_id)
            if user is None:
                raise BootstrapError("user does not exist")
            if user.deleted is not False:
                raise BootstrapError("user is not eligible")
            session.add(
                nc_leave_hr_reviewer(
                    user_id=user_id,
                    is_active=True,
                    created_by=None,
                )
            )
            session.flush()
    except IntegrityError as exc:
        raise BootstrapError("HR reviewer bootstrap already completed") from exc
    return user_id


def run_bootstrap_command(
    user_id: uuid.UUID,
    *,
    session_factory,
    confirm_database: str | None = None,
) -> str:
    """Commit one bootstrap transaction and return the success message.

    The ``yes`` gate and the user id are checked first. The database name
    is printed next, and ``confirm_database`` must equal that name. Only
    then is ``session_factory`` called. A failure rolls the session back
    and does not write the audit log. The printed name, the log, and the
    success message do not contain a URL, a username, or a password.
    """

    _require_bootstrap_confirm()
    user_id = _user_id(user_id)
    target = _configured_database_name()
    print(f"target database: {target}", flush=True)
    if confirm_database is None or confirm_database == "":
        raise BootstrapError("confirmation of the target database is required")
    if confirm_database != target:
        raise BootstrapError("target database confirmation does not match")
    session = session_factory()
    try:
        bootstrap_hr_reviewer(session, user_id)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    _log_bootstrap(user_id)
    return f"bootstrapped HR reviewer {user_id}"


def execute_command(argv: list[str] | None, *, session_factory) -> str:
    """Validate ``argv`` and then run one existing leave operation.

    Invalid years, periods, and limits raise before ``session_factory`` is
    called. Upfront, accrual, and year-end then open one read session to
    list active employees and one transaction per employee after that. A
    failure rolls that employee back and processing continues. Requeue uses
    one session. ``outbox-worker`` passes the factory to the existing
    per-event worker.
    """

    args = _parse_args(argv)
    if args.command == "bootstrap-hr-reviewer":
        return run_bootstrap_command(
            args.user_id,
            session_factory=session_factory,
            confirm_database=args.confirm_database,
        )
    if args.command == "upfront":
        _require_upfront_year(args.year)
        label = f"upfront {args.year}"
        _commit_each(
            session_factory,
            lambda session, job_code: _upfront_employee(session, job_code, args.year),
            command=label,
        )
        return label
    if args.command == "accrue":
        as_of = date.today()
        label = f"accrue {args.period.isoformat()}"
        _commit_each(
            session_factory,
            lambda session, job_code: _accrue_employee(
                session, job_code, args.period, as_of
            ),
            command=label,
        )
        return label
    if args.command == "year-end":
        _require_year(args.year)
        label = f"year-end {args.year}"
        _commit_each(
            session_factory,
            lambda session, job_code: _year_end_employee(session, job_code, args.year),
            command=label,
        )
        return label
    if args.command == "expiry-notices":
        label = f"expiry-notices {args.on.isoformat()}"
        _commit_items(
            session_factory,
            _read_items(session_factory, lambda session: plan_expiry_notices(session, args.on)),
            insert_expiry_notice,
            command=label,
            subject="notice",
        )
        return label
    if args.command == "approval-reminders":
        label = f"approval-reminders {args.on.isoformat()}"
        _commit_items(
            session_factory,
            _read_items(
                session_factory,
                lambda session: plan_approval_reminders(session, args.on),
            ),
            insert_approval_reminder,
            command=label,
            subject="request",
        )
        return label
    if args.command == "outbox-worker":
        from workers.leave_outbox_worker import run as run_outbox_events

        outcomes = run_outbox_events(session_factory, limit=args.limit)
        return f"outbox-worker delivered {len(outcomes)}"
    if args.command == "requeue-outbox":
        return _commit(
            session_factory,
            lambda session: requeue_outbox(session, args.outbox_id),
            f"requeue-outbox {args.outbox_id}",
        )
    raise ValueError(f"unknown command {args.command}")


def main(argv: list[str] | None = None) -> None:
    """Run one operator command.

    Argument errors and the bootstrap gate exit before a session is opened.
    A valid command uses the application session. Employee failures are
    printed to stderr and the process exits with status 1.
    """

    try:
        message = execute_command(argv, session_factory=_application_session)
    except (ValueError, BootstrapError, NoticeError) as exc:
        raise SystemExit(str(exc)) from exc
    except EmployeeBatchError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    print(message)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m services.leave.commands")
    commands = parser.add_subparsers(dest="command", required=True)
    upfront = commands.add_parser("upfront")
    upfront.add_argument("--year", type=int, required=True)
    accrue = commands.add_parser("accrue")
    accrue.add_argument("--period", type=_parse_period, required=True)
    year_end = commands.add_parser("year-end")
    year_end.add_argument("--year", type=int, required=True)
    expiry = commands.add_parser("expiry-notices")
    expiry.add_argument("--on", type=_parse_on, required=True)
    reminders = commands.add_parser("approval-reminders")
    reminders.add_argument("--on", type=_parse_on, required=True)
    outbox = commands.add_parser("outbox-worker")
    outbox.add_argument("--limit", type=_parse_limit)
    requeue = commands.add_parser("requeue-outbox")
    requeue.add_argument("--outbox-id", type=uuid.UUID, required=True)
    bootstrap = commands.add_parser("bootstrap-hr-reviewer")
    bootstrap.add_argument("--user-id", type=uuid.UUID, required=True)
    bootstrap.add_argument("--confirm-database", default=None)
    return parser.parse_args(argv)


def _commit(session_factory, operation, message: str) -> str:
    session = session_factory()
    try:
        operation(session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    return message


def _commit_each(session_factory, operation, *, command: str) -> None:
    """Commit ``operation(session, job_code)`` once per active employee.

    The employee list is read on its own session and that session is closed
    before the first employee transaction starts. Each employee then gets a
    new session. Every leave type for that employee runs inside it, and the
    session commits only after those calls return. A failure rolls that
    session back, closes it, and the next employee still runs. After the
    last employee, any failures are raised together.
    """

    failures: list[EmployeeFailure] = []
    for job_code in _job_codes(session_factory):
        session = session_factory()
        try:
            try:
                operation(session, job_code)
                session.commit()
            except Exception as exc:
                _rollback_session(session)
                failure = EmployeeFailure(job_code, _public_error(exc))
                failures.append(failure)
                _COMMAND_LOGGER.warning("employee %s failed: %s", job_code, failure.error)
        finally:
            try:
                session.close()
            except Exception:
                _COMMAND_LOGGER.warning("employee session close failed")
    if failures:
        raise EmployeeBatchError(command, tuple(failures))


def _commit_items(session_factory, items, operation, *, command: str, subject: str) -> None:
    """Commit ``operation(session, item)`` once per planned notice or reminder.

    The plan is read on its own session before this loop. Each item then
    gets a new session. A failure rolls that session back and the next
    item still runs. After the last item, any failures are raised together.
    """

    failures: list[EmployeeFailure] = []
    for item in items:
        session = session_factory()
        try:
            try:
                operation(session, item)
                session.commit()
            except Exception as exc:
                _rollback_session(session, label=subject)
                failure = EmployeeFailure(item.subject_id, _public_error(exc))
                failures.append(failure)
                _COMMAND_LOGGER.warning(
                    "%s %s failed: %s", subject, failure.job_code, failure.error
                )
        finally:
            try:
                session.close()
            except Exception:
                _COMMAND_LOGGER.warning("%s session close failed", subject)
    if failures:
        raise EmployeeBatchError(command, tuple(failures), subject=subject)


def _read_items(session_factory, planner):
    """Return a detached plan, then close the read session."""

    session = session_factory()
    try:
        return planner(session)
    finally:
        try:
            session.rollback()
        finally:
            session.close()


def _rollback_session(session, *, label: str = "employee") -> None:
    """Roll back one command session without hiding the original failure."""

    try:
        session.rollback()
    except Exception:
        _COMMAND_LOGGER.warning("%s session rollback failed", label)


def _public_error(exc: BaseException) -> str:
    """Return an operator-facing error without a URL or an email address."""

    text = " ".join(str(exc).split())
    if "://" in text:
        return type(exc).__name__
    return f"{type(exc).__name__}: {_EMAIL.sub('[redacted]', text)}"


def _job_codes(session_factory) -> tuple[uuid.UUID, ...]:
    """Return active employee ids, then close the read session."""

    session = session_factory()
    try:
        return tuple(employee.job_code for employee in _active_employees(session))
    finally:
        try:
            session.rollback()
        finally:
            session.close()


def _require_upfront_year(leave_year: int) -> None:
    if type(leave_year) is not int or leave_year < MIN_LEAVE_YEAR or leave_year > MAX_LEAVE_YEAR:
        raise ValueError(
            f"leave_year must be an integer from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )


def _require_year(leave_year: int) -> None:
    """Reject a year whose next-year snapshot would pass ``MAX_LEAVE_YEAR``."""

    if type(leave_year) is not int or leave_year < MIN_LEAVE_YEAR or leave_year >= MAX_LEAVE_YEAR:
        raise ValueError(
            f"leave_year must be an integer from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR - 1}"
        )


def _parse_period(value: str) -> date:
    try:
        year_text, month_text, day_text = value.split("-")
        parsed = date(int(year_text), int(month_text), int(day_text))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "period must be YYYY-MM-DD and the last day of that month"
        ) from exc
    if parsed.year < MIN_LEAVE_YEAR or parsed.year > MAX_LEAVE_YEAR:
        raise argparse.ArgumentTypeError(
            f"period year must be from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )
    last_day = calendar.monthrange(parsed.year, parsed.month)[1]
    if parsed.day != last_day:
        raise argparse.ArgumentTypeError(
            "period must be YYYY-MM-DD and the last day of that month"
        )
    return parsed


def _parse_on(value: str) -> date:
    try:
        year_text, month_text, day_text = value.split("-")
        parsed = date(int(year_text), int(month_text), int(day_text))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("on must be YYYY-MM-DD") from exc
    if parsed.year < MIN_LEAVE_YEAR or parsed.year > MAX_LEAVE_YEAR:
        raise argparse.ArgumentTypeError(
            f"on year must be from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )
    return parsed


def _parse_limit(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("limit must be a positive integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("limit must be a positive integer")
    return parsed


def _require_bootstrap_confirm() -> None:
    if os.environ.get(_BOOTSTRAP_CONFIRM) != "yes":
        raise BootstrapError(f"{_BOOTSTRAP_CONFIRM} must be yes")


def _configured_database_name() -> str:
    """Return the database name from ``DATABASE_URL`` without connecting."""

    configured = os.environ.get("DATABASE_URL")
    if configured is None or configured.strip() == "":
        raise BootstrapError("DATABASE_URL does not name a database")
    name = urlparse(configured.strip()).path.lstrip("/").split("/")[0]
    if name == "":
        raise BootstrapError("DATABASE_URL does not name a database")
    return name


def _user_id(value: object) -> uuid.UUID:
    if value is None:
        raise BootstrapError("user_id is required")
    if type(value) is not uuid.UUID:
        raise BootstrapError("user_id must be a UUID")
    return value


def _lock_reviewer_table(session: Session) -> None:
    """Serialize bootstrap against every other writer of the reviewer table."""

    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return
    table = nc_leave_hr_reviewer.__table__
    schema = table.schema
    translate = bind.get_execution_options().get("schema_translate_map") or {}
    schema = translate.get(schema, schema)
    preparer = bind.dialect.identifier_preparer
    qualified = preparer.quote(table.name)
    if schema:
        qualified = f"{preparer.quote_schema(schema)}.{qualified}"
    session.execute(text(f"LOCK TABLE {qualified} IN EXCLUSIVE MODE"))


def _log_bootstrap(user_id: uuid.UUID) -> None:
    _BOOTSTRAP_LOGGER.info(
        "bootstrapped HR reviewer user_id=%s os_user=%s at=%s",
        user_id,
        getpass.getuser(),
        datetime.now(timezone.utc).isoformat(),
    )


def _application_session() -> Session:
    from database import SessionLocal

    return SessionLocal()


def _active_employees(session: Session) -> list[nc_EmployeeDetails]:
    return list(
        session.scalars(
            select(nc_EmployeeDetails)
            .where(nc_EmployeeDetails.deleted == False)  # noqa: E712
            .order_by(nc_EmployeeDetails.job_code)
        ).all()
    )


if __name__ == "__main__":
    main()
