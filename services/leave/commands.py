"""Operator commands for allocation, year-end, outbox delivery, and bootstrap.

Business rules stay in the leave services. ``run_upfront``, ``run_accrue``,
``run_year_end``, ``run_outbox_worker``, and ``requeue_outbox`` use the
session they are given and do not commit or roll it back. A process that
owns the transaction commits after the call returns. Year-end is one
service call per employee and leave type. The outbox worker command on
this session delivers every currently due event; the worker module commits
one event at a time when it is given a session factory.

``bootstrap_hr_reviewer`` inserts the first HR reviewer in the caller's
transaction and does not commit. ``run_bootstrap_command`` is the one-time
operator path. It runs only when ``LEAVE_HR_BOOTSTRAP_CONFIRM`` is exactly
``yes``. It then prints the database name from ``DATABASE_URL`` and
continues only when ``--confirm-database`` is that same name. The session
opens after both checks. The log records the user id, the OS user, and
the timestamp. It does not record the confirmation value, the database
URL, or credentials. The other commands do not open a database connection.

This module is not mounted on the FastAPI application.
"""

import argparse
import calendar
import getpass
import logging
import os
import uuid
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


class BootstrapError(Exception):
    """The one-time HR reviewer bootstrap was refused."""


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
        for type_code in _UPFRONT_TYPES:
            outcomes.append(
                allocate_upfront(session, employee.job_code, leave_year, type_code)
            )
    return tuple(outcomes)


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
        accrue_month(
            session,
            employee.job_code,
            accrual_period,
            as_of=today,
        )
        for employee in _active_employees(session)
    ]
    return tuple(outcomes)


def run_year_end(session: Session, leave_year: int) -> tuple[YearEndOutcome, ...]:
    """Close one leave year for every active employee and leave type.

    Each call to ``process_year_end`` is one employee and one type. A missing
    snapshot is an absent outcome. A second call finds the same idempotency
    keys and does not post again.
    """

    _require_year(leave_year)
    outcomes = [
        process_year_end(
            session,
            job_code=employee.job_code,
            type_code=type_code,
            leave_year=leave_year,
        )
        for employee in _active_employees(session)
        for type_code in ("CL", "SL", "EL")
    ]
    return tuple(outcomes)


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


def main(argv: list[str] | None = None) -> None:
    """Parse a command.

    Allocation, year-end, and outbox commands do not open a database. The
    bootstrap command opens one session only after the ``yes`` gate and the
    database-name confirmation both pass.
    """

    args = _parse_args(argv)
    if args.command == "bootstrap-hr-reviewer":
        try:
            message = run_bootstrap_command(
                args.user_id,
                session_factory=_application_session,
                confirm_database=args.confirm_database,
            )
        except BootstrapError as exc:
            raise SystemExit(str(exc)) from exc
        print(message)
        return
    raise SystemExit(
        "upfront, accrue, year-end, outbox-worker, and requeue-outbox do not "
        "open a database connection. Call run_upfront, run_accrue, run_year_end, "
        "run_outbox_worker, or requeue_outbox with the caller session."
    )


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m services.leave.commands")
    commands = parser.add_subparsers(dest="command", required=True)
    upfront = commands.add_parser("upfront")
    upfront.add_argument("--year", type=int, required=True)
    accrue = commands.add_parser("accrue")
    accrue.add_argument("--period", type=_parse_period, required=True)
    year_end = commands.add_parser("year-end")
    year_end.add_argument("--year", type=int, required=True)
    commands.add_parser("outbox-worker")
    requeue = commands.add_parser("requeue-outbox")
    requeue.add_argument("--outbox-id", type=uuid.UUID, required=True)
    bootstrap = commands.add_parser("bootstrap-hr-reviewer")
    bootstrap.add_argument("--user-id", type=uuid.UUID, required=True)
    bootstrap.add_argument("--confirm-database", default=None)
    return parser.parse_args(argv)


def _require_year(leave_year: int) -> None:
    """Reject a year whose next-year snapshot would pass ``MAX_LEAVE_YEAR``."""

    if type(leave_year) is not int or leave_year < MIN_LEAVE_YEAR or leave_year >= MAX_LEAVE_YEAR:
        raise ValueError(
            f"leave_year must be an integer from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR - 1}"
        )


def _parse_period(value: str) -> date:
    try:
        year_text, month_text, day_text = value.split("-")
        return date(int(year_text), int(month_text), int(day_text))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "period must be YYYY-MM-DD and the last day of that month"
        ) from exc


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
