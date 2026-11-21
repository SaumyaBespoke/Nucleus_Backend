"""Employee Details / employment in-app notification triggers.

Messages stay generic: no names of managers, no dates, and no other
confidential employment details are placed in the notification body.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from services.notifications.inbox import (
    EMPLOYEE_PROFILE_DESTINATION,
    MODULE_EMPLOYEE_DETAILS,
    create_in_app_notification,
)

# Profile fields that warrant notifying the employee when HR updates them.
MEANINGFUL_PROFILE_FIELDS = frozenset(
    {
        "first_name",
        "middle_name",
        "last_name",
        "full_name",
        "dob",
        "gender",
        "blood_group",
        "marital_status",
        "nationality",
        "father_name",
        "mother_name",
        "spouse_name",
        "marriage_date",
        "is_disabled",
        "disability_detail",
    }
)


def notify_profile_updated(session: Session, *, employee, changed_fields: list[str]) -> None:
    """Notify the employee after an HR-authored meaningful profile change."""
    recipient = getattr(employee, "user_id", None)
    if recipient is None:
        return
    meaningful = sorted(set(changed_fields) & MEANINGFUL_PROFILE_FIELDS)
    if not meaningful:
        return
    create_in_app_notification(
        session,
        recipient_user_id=recipient,
        module=MODULE_EMPLOYEE_DETAILS,
        notification_type="employee_profile_updated",
        title="Profile information updated",
        body="Important information on your employee profile was updated.",
        resource_key=(
            f"employee_profile:{employee.job_code}:"
            f"{'-'.join(meaningful)}:{date.today().isoformat()}"
        ),
        destination=EMPLOYEE_PROFILE_DESTINATION,
    )


def notify_joining_date_updated(session: Session, *, employee) -> None:
    recipient = getattr(employee, "user_id", None)
    if recipient is None:
        return
    create_in_app_notification(
        session,
        recipient_user_id=recipient,
        module=MODULE_EMPLOYEE_DETAILS,
        notification_type="employee_joining_date_updated",
        title="Employment details updated",
        body="Your employment joining date was updated.",
        resource_key=(
            f"employee_joining:{employee.job_code}:{date.today().isoformat()}"
        ),
        destination=EMPLOYEE_PROFILE_DESTINATION,
    )


def notify_employment_fields_updated(
    session: Session,
    *,
    employee,
    last_working_changed: bool,
    manager_changed: bool,
) -> None:
    recipient = getattr(employee, "user_id", None)
    if recipient is None:
        return
    if manager_changed:
        create_in_app_notification(
            session,
            recipient_user_id=recipient,
            module=MODULE_EMPLOYEE_DETAILS,
            notification_type="employee_reporting_manager_updated",
            title="Reporting manager updated",
            body="Your reporting manager assignment was updated.",
            resource_key=(
                f"employee_manager:{employee.job_code}:{date.today().isoformat()}"
            ),
            destination=EMPLOYEE_PROFILE_DESTINATION,
        )
    if last_working_changed:
        create_in_app_notification(
            session,
            recipient_user_id=recipient,
            module=MODULE_EMPLOYEE_DETAILS,
            notification_type="employee_last_working_date_updated",
            title="Employment details updated",
            body="Your employment end date was updated.",
            resource_key=(
                f"employee_last_working:{employee.job_code}:{date.today().isoformat()}"
            ),
            destination=EMPLOYEE_PROFILE_DESTINATION,
        )
