"""Active employee, reporting manager, and HR reviewer resolution.

Leave ownership stays ``nc_employee_details.job_code``. The caller passes
the authenticated ``member_id``, which is ``nc_user.user_id``. HR authority
is an active ``nc_leave_hr_reviewer`` row. ``accessLevel`` is not read.

The reporting manager is the mapped ``reporting_manager_user_id`` column.
A null value stays null. A missing attribute is not treated as null. This
module does not read ``nc_project`` and does not choose another user.

The caller owns the transaction. This module does not commit or roll back.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_hr_reviewer


class IdentityError(Exception):
    """The identity operation was refused."""

    status_code = 400


class EmployeeNotFound(IdentityError):
    """No active employee record exists for this user."""

    status_code = 404


class AmbiguousEmployee(IdentityError):
    """More than one active employee record exists for this user."""

    status_code = 409


def resolve_active_employee(
    session: Session, member_id: uuid.UUID
) -> nc_EmployeeDetails:
    """Return the one active employee for ``member_id``.

    Active means ``deleted`` is false. A null ``deleted`` flag is not an
    active record. Zero matches are not found. More than one is a conflict.
    """

    user_id = _user_id(member_id, "member_id")
    rows = list(
        session.scalars(
            select(nc_EmployeeDetails)
            .where(
                nc_EmployeeDetails.user_id == user_id,
                nc_EmployeeDetails.deleted == False,  # noqa: E712
            )
            .limit(2)
        ).all()
    )
    if not rows:
        raise EmployeeNotFound("No active employee record exists for this user")
    if len(rows) > 1:
        raise AmbiguousEmployee(
            "Multiple active employee records exist for this user"
        )
    return rows[0]


def resolve_reporting_manager(employee: nc_EmployeeDetails) -> uuid.UUID | None:
    """Return the employee's reporting-manager login, or None when unset.

    The value is the mapped ``reporting_manager_user_id`` column. None is
    not replaced with another user.
    """

    manager_id = employee.reporting_manager_user_id
    if manager_id is None:
        return None
    return _user_id(manager_id, "reporting_manager_user_id")


def is_active_hr_reviewer(session: Session, user_id: uuid.UUID) -> bool:
    """Return whether ``user_id`` has an active HR reviewer row.

    A missing row and an inactive row are not HR. The user's access level
    is not consulted.
    """

    reviewer = session.get(nc_leave_hr_reviewer, _user_id(user_id, "user_id"))
    return reviewer is not None and reviewer.is_active is True


def _user_id(value: uuid.UUID, name: str) -> uuid.UUID:
    if type(value) is uuid.UUID:
        return value
    raise IdentityError(f"{name} must be a UUID")
