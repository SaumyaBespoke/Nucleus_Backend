"""Operator commands for allocation, year-end, and outbox delivery.

Business rules stay in the leave services. ``run_upfront``, ``run_accrue``,
``run_year_end``, ``run_outbox_worker``, and ``requeue_outbox`` use the
session they are given and do not commit or roll it back. A process that
owns the transaction commits after the call returns. Year-end is one
service call per employee and leave type. The outbox worker command on
this session delivers every currently due event; the worker module commits
one event at a time when it is given a session factory.

This module does not open ``DATABASE_URL`` and it is not mounted on the
FastAPI application.
"""

import argparse
import calendar
import uuid
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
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


def main(argv: list[str] | None = None) -> None:
    """Parse a command and refuse to open a database.

    The caller supplies the session and commits that session. This entry
    point does not read ``DATABASE_URL``.
    """

    _parse_args(argv)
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


def _active_employees(session: Session) -> list[nc_EmployeeDetails]:
    return list(
        session.scalars(
            select(nc_EmployeeDetails)
            .where(nc_EmployeeDetails.deleted == False)  # noqa: E712
            .order_by(nc_EmployeeDetails.job_code)
        ).all()
    )
