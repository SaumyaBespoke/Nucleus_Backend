"""Confirmed Employee Details writes.

The handler runs only after a confirmation row has been claimed. It uses the
authenticated member id and the stored job code, then calls the employment
service without committing that service's transaction.
"""

from datetime import date
import uuid

from services.ai.employee.section_mutations import SECTION_HANDLERS
from services.ai.employee.self_service_mutations import SELF_SERVICE_HANDLERS
from services.leave.policy_service import set_employment_dates, set_joining_date
import security


SET_JOINING_DATE = "set_employee_joining_date"
SET_LAST_WORKING_DATE = "set_employee_last_working_date"
SET_REPORTING_MANAGER = "set_employee_reporting_manager"


def _expect_current(session, member_id, job_code, field: str, arguments: dict, label: str) -> None:
    """Refuse (409) when the value changed after the Confirm card showed it.

    HR authority is checked first, exactly as the employment service does, so a
    caller who may not make this change gets the same refusal as before. The
    employee row is then locked, so the check and the write see the same value.
    """
    from fastapi import HTTPException

    from services.ai.confirmation import ConfirmationInvalid
    from services.leave.policy_service import PolicyForbidden, _lock_employee

    security.lock_hr_admin(session, uuid.UUID(str(member_id)), PolicyForbidden)
    if "expected_current" not in arguments:
        raise ConfirmationInvalid()
    employee = _lock_employee(session, job_code)
    current = getattr(employee, field)
    if (None if current is None else str(current)) != arguments["expected_current"]:
        raise HTTPException(status_code=409, detail=f"The {label} changed after the card was shown. Ask again.")


def set_employee_joining_date(session, member_id, arguments: dict) -> dict:
    """Recheck HR authority and set the stored employee's joining date."""
    security.get_request_user({"member_id": str(member_id)}, session)
    job_code, joining = _job_and_date(arguments, "date_of_joining")
    _expect_current(session, member_id, job_code, "date_of_joining", arguments, "joining date")
    updated = set_joining_date(
        session,
        actor_user_id=member_id,
        job_code=job_code,
        date_of_joining=joining,
    )
    return _employment(updated)


def set_employee_last_working_date(session, member_id, arguments: dict) -> dict:
    """Recheck HR authority and set the stored employee's last working date."""
    security.get_request_user({"member_id": str(member_id)}, session)
    job_code, last_working = _job_and_date(arguments, "last_working_date")
    _expect_current(session, member_id, job_code, "last_working_date", arguments, "last working date")
    updated = set_employment_dates(
        session,
        actor_user_id=member_id,
        job_code=job_code,
        last_working_date=last_working,
    )
    return _employment(updated)


def set_employee_reporting_manager(session, member_id, arguments: dict) -> dict:
    """Recheck HR authority and set the stored employee's reporting manager."""
    security.get_request_user({"member_id": str(member_id)}, session)
    try:
        job_code = _uuid(arguments, "job_code")
        manager_id = _optional_uuid(arguments, "reporting_manager_user_id")
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc
    _expect_current(session, member_id, job_code, "reporting_manager_user_id", arguments, "reporting manager")
    updated = set_employment_dates(
        session,
        actor_user_id=member_id,
        job_code=job_code,
        reporting_manager_user_id=manager_id,
    )
    return _employment(updated)


def _job_and_date(arguments: dict, name: str) -> tuple[uuid.UUID, date | None]:
    try:
        return _uuid(arguments, "job_code"), _optional_date(arguments, name)
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc


def _employment(record) -> dict:
    return {
        "job_code": record.job_code,
        "date_of_joining": record.date_of_joining,
        "last_working_date": record.last_working_date,
        "reporting_manager_user_id": record.reporting_manager_user_id,
    }


def _uuid(arguments: dict, name: str) -> uuid.UUID:
    return uuid.UUID(str(arguments[name]))


def _optional_uuid(arguments: dict, name: str) -> uuid.UUID | None:
    value = arguments[name]
    if value is None:
        return None
    return uuid.UUID(str(value))


def _optional_date(arguments: dict, name: str) -> date | None:
    value = arguments[name]
    if value is None:
        return None
    if type(value) is not str:
        raise TypeError(name)
    return date.fromisoformat(value)


EMPLOYEE_HANDLERS = {
    SET_JOINING_DATE: set_employee_joining_date,
    SET_LAST_WORKING_DATE: set_employee_last_working_date,
    SET_REPORTING_MANAGER: set_employee_reporting_manager,
}
EMPLOYEE_HANDLERS.update(SELF_SERVICE_HANDLERS)
EMPLOYEE_HANDLERS.update(SECTION_HANDLERS)
