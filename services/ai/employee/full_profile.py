"""The signed-in user's complete profile for the assistant (QA #8 and #10).

"Show my profile" should show everything the user can see about themselves in
one answer, including job details. This reuses the Profile page's overview
(services.profile_overview) and adds the job block and the section lists.

Own data only: the member id always comes from the request. Family members and
nominees stay as counts (their details have dedicated tools). Bank details,
PAN, Aadhaar and other identity documents are never included. Internal ids are
removed so the model cannot show them.
"""

from __future__ import annotations

from services.employee.profile_sections import (
    list_own_education,
    list_own_emergency_contacts,
    list_own_previous_employment,
)
from services.profile_overview import own_profile_summary

# Internal identifiers that mean nothing to a reader.
_HIDDEN_KEYS = frozenset({"tid", "job_code", "employee_code", "user_id", "member_id"})


def _safe(read, default):
    """One missing section must not hide the rest of the profile."""
    try:
        return read()
    except Exception:
        return default


def _clean(row):
    if not isinstance(row, dict):
        return row
    return {key: value for key, value in row.items() if key not in _HIDDEN_KEYS}


def _job_block(db, current_user: dict, summary: dict) -> dict:
    """Job title, responsibilities, project and client for the user's job record."""
    from models.client import nc_client
    from models.employeeDetails import nc_EmployeeDetails
    from models.jobDetails import nc_job_role
    from models.project import nc_project
    from services.personal_info import not_deleted

    responsibilities = project = client = None
    employee = (
        db.query(nc_EmployeeDetails)
        .filter(
            nc_EmployeeDetails.user_id == current_user["member_id"],
            not_deleted(nc_EmployeeDetails.deleted),
        )
        .first()
    )
    role = None
    if employee is not None:
        role = db.query(nc_job_role).filter(nc_job_role.job_code == employee.job_code).first()
    if role is not None:
        responsibilities = role.job_responsiblities
        if role.project_code:
            row = _safe(
                lambda: db.query(nc_project).filter(nc_project.project_code == role.project_code).first(),
                None,
            )
            project = getattr(row, "project_Name", None)
        if role.client_code:
            row = _safe(
                lambda: db.query(nc_client).filter(nc_client.client_code == role.client_code).first(),
                None,
            )
            client = getattr(row, "client_Name", None)
    return {
        "job_title": summary.get("job_title"),
        "responsibilities": responsibilities,
        "employee_code": summary.get("employee_code"),
        "date_of_joining": summary.get("date_of_joining"),
        "reporting_manager": summary.get("reporting_manager"),
        "work_email": summary.get("work_email"),
        "project": project,
        "client": client,
    }


def own_full_profile(db, current_user: dict) -> dict:
    """Every profile section the signed-in user may see about themselves."""
    summary = own_profile_summary(db, current_user)
    if not summary.get("found"):
        return {"found": False}
    on_file = summary.get("on_file") or {}
    emergency = _safe(lambda: list_own_emergency_contacts(db, current_user=current_user), [])
    education = _safe(lambda: list_own_education(db, current_user=current_user), [])
    previous = _safe(lambda: list_own_previous_employment(db, current_user=current_user), [])
    # Read last: a failed lookup here must not affect the sections above.
    job = _safe(
        lambda: _job_block(db, current_user, summary),
        {
            "job_title": summary.get("job_title"),
            "employee_code": summary.get("employee_code"),
            "date_of_joining": summary.get("date_of_joining"),
            "reporting_manager": summary.get("reporting_manager"),
            "work_email": summary.get("work_email"),
        },
    )
    return {
        "found": True,
        "personal": {
            "name": summary.get("name"),
            **_clean(summary.get("demographics") or {}),
        },
        "job": job,
        "contact": _clean(summary.get("contact")),
        "emergency_contacts": [_clean(row) for row in emergency],
        "education": [_clean(row) for row in education],
        "previous_employment": [_clean(row) for row in previous],
        "family_members_on_file": on_file.get("family_members", 0),
        "nominees_on_file": on_file.get("nominees", 0),
        "profile_completeness": summary.get("profile_completeness"),
    }
