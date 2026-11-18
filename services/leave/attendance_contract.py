"""Read-only approved-leave sessions for a future attendance module.

Each row is one half day. A full day is two rows, ``first_half`` and
``second_half``. A cancelled session has ``blocks_calendar`` false and is
omitted, including when the request header is still approved. Pending,
rejected, and cancelled requests are omitted.

This module does not create an attendance table and does not change leave.
The caller owns the transaction.
"""

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_request import nc_leave_request, nc_leave_request_day


class AttendanceContractError(ValueError):
    """The attendance read was refused."""

    status_code = 422


class AttendanceContractNotFound(AttendanceContractError):
    """The employee does not exist."""

    status_code = 404


@dataclass(frozen=True, slots=True)
class ApprovedSession:
    """One approved half day that still occupies the calendar."""

    job_code: uuid.UUID
    leave_request_code: uuid.UUID
    leave_request_day_id: uuid.UUID
    type_code: str
    leave_date: date
    session: str
    quantity: Decimal


def approved_sessions(
    session: Session,
    *,
    job_code: uuid.UUID | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[ApprovedSession, ...]:
    """Return approved sessions that still block the calendar.

    ``job_code`` limits the result to one employee. ``start_date`` and
    ``end_date`` are inclusive. Omit both to read every approved session.
    """

    selected_job = _optional_employee(session, job_code)
    start = _optional_date(start_date, "start_date")
    end = _optional_date(end_date, "end_date")
    if start is not None and end is not None and start > end:
        raise AttendanceContractError("start_date must be on or before end_date")
    statement = (
        select(nc_leave_request_day, nc_leave_request.type_code)
        .join(
            nc_leave_request,
            nc_leave_request.leave_request_code
            == nc_leave_request_day.leave_request_code,
        )
        .where(
            nc_leave_request.status == "approved",
            nc_leave_request_day.blocks_calendar.is_(True),
        )
        .order_by(
            nc_leave_request_day.job_code,
            nc_leave_request_day.leave_date,
            nc_leave_request_day.session,
            nc_leave_request_day.leave_request_day_id,
        )
    )
    if selected_job is not None:
        statement = statement.where(nc_leave_request_day.job_code == selected_job)
    if start is not None:
        statement = statement.where(nc_leave_request_day.leave_date >= start)
    if end is not None:
        statement = statement.where(nc_leave_request_day.leave_date <= end)
    return tuple(
        ApprovedSession(
            job_code=day.job_code,
            leave_request_code=day.leave_request_code,
            leave_request_day_id=day.leave_request_day_id,
            type_code=type_code,
            leave_date=day.leave_date,
            session=day.session,
            quantity=day.quantity,
        )
        for day, type_code in session.execute(statement).all()
    )


def _optional_employee(session: Session, job_code: uuid.UUID | None) -> uuid.UUID | None:
    if job_code is None:
        return None
    if type(job_code) is not uuid.UUID:
        raise AttendanceContractError("job_code must be a UUID")
    if session.get(nc_EmployeeDetails, job_code) is None:
        raise AttendanceContractNotFound("employee does not exist")
    return job_code


def _optional_date(value: date | None, name: str) -> date | None:
    if value is None:
        return None
    if type(value) is not date:
        raise AttendanceContractError(f"{name} must be a date")
    return value
