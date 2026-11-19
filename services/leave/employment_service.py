"""Read employment facts from the employee record.

``nc_employee_details`` owns ``date_of_joining``, ``last_working_date``,
``reporting_manager_user_id``, and the ``deleted`` flag. This module only
reads the caller's active row. It does not insert a manager relationship
and it does not write those columns.

The caller owns the transaction. This module does not commit or roll back.
"""

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from models.user import nc_user
from services.leave.identity import (
    resolve_active_employee,
    resolve_reporting_manager,
)


@dataclass(frozen=True)
class EmploymentFacts:
    """Employment values the leave module consumes."""

    job_code: uuid.UUID
    date_of_joining: date | None
    last_working_date: date | None
    reporting_manager_user_id: uuid.UUID | None
    active: bool
    user_status: int | None


def read_own_employment(session: Session, member_id: uuid.UUID) -> EmploymentFacts:
    """Return the caller's joining date, last working date, and manager.

    The manager is ``reporting_manager_user_id``. A null value stays null.
    ``active`` is true only when ``deleted`` is false, which is already
    required to resolve the row. ``user_status`` is the integer on
    ``nc_user`` and is not translated into a role.
    """

    employee = resolve_active_employee(session, member_id)
    user = session.get(nc_user, employee.user_id)
    return EmploymentFacts(
        job_code=employee.job_code,
        date_of_joining=employee.date_of_joining,
        last_working_date=employee.last_working_date,
        reporting_manager_user_id=resolve_reporting_manager(employee),
        active=employee.deleted is False,
        user_status=None if user is None else user.status,
    )
