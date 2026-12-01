"""Profile overview for the dashboard Profile page (GET /me/profile).

Read-only. Family and nominee details appear only as counts; identity
documents and bank data are never included.
"""

from __future__ import annotations

from services.employee.profile_sections import (
    list_own_education,
    list_own_emergency_contacts,
    list_own_family,
    list_own_nominees,
    list_own_previous_employment,
)
from services.employee.self_service import get_own_contact, get_own_demographics


def _safe(read, default):
    """One missing section must not hide the rest of the overview."""
    try:
        return read()
    except Exception:
        return default


def own_profile_summary(db, current_user: dict) -> dict:
    """Assemble the signed-in user's profile overview from the existing section reads.

    Family and nominee *details* stay behind their dedicated tools; only counts
    appear here. Identity documents and bank data are never included.
    """
    from models.employeeDetails import nc_EmployeeDetails
    from models.jobDetails import nc_job_role
    from models.user import nc_user
    from services.personal_info import not_deleted, profile_completeness, work_email_for

    employee = (
        db.query(nc_EmployeeDetails)
        .filter(nc_EmployeeDetails.user_id == current_user["member_id"], not_deleted(nc_EmployeeDetails.deleted))
        .first()
    )
    if employee is None:
        return {"found": False}
    user = db.query(nc_user).filter(nc_user.user_id == employee.user_id).first()
    manager = None
    if employee.reporting_manager_user_id:
        boss = db.query(nc_user).filter(nc_user.user_id == employee.reporting_manager_user_id).first()
        if boss is not None:
            manager = {"name": " ".join(filter(None, [boss.firstName, boss.lastName])), "work_email": boss.emailID}
    role = db.query(nc_job_role).filter(nc_job_role.job_code == employee.job_code).first()
    raw = _safe(lambda: profile_completeness(db, employee), None)
    completeness = {"percent": raw["percent"], "missing": list(raw["missing"])} if raw else None
    return {
        "found": True,
        "name": employee.full_name or " ".join(filter(None, [employee.first_name, employee.last_name])),
        "employee_code": employee.employee_code,
        "work_email": _safe(lambda: work_email_for(db, employee), user.emailID if user else None),
        "job_title": getattr(role, "job_role", None),
        "date_of_joining": employee.date_of_joining.isoformat() if employee.date_of_joining else None,
        "reporting_manager": manager,
        "contact": _safe(lambda: get_own_contact(db, current_user=current_user), None),
        "demographics": _safe(lambda: get_own_demographics(db, current_user=current_user), None),
        "on_file": {
            "emergency_contacts": len(_safe(lambda: list_own_emergency_contacts(db, current_user=current_user), [])),
            "education": len(_safe(lambda: list_own_education(db, current_user=current_user), [])),
            "previous_employment": len(_safe(lambda: list_own_previous_employment(db, current_user=current_user), [])),
            "family_members": len(_safe(lambda: list_own_family(db, current_user=current_user), [])),
            "nominees": len(_safe(lambda: list_own_nominees(db, current_user=current_user), [])),
        },
        "profile_completeness": completeness,
    }
