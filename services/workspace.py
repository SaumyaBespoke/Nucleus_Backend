"""The signed-in user's workspace: personas and what the shell may offer.

``personas`` and ``capabilities`` only decide what the UI shows. Each
endpoint still checks access on its own.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, or_

import security
from models.employeeDetails import nc_EmployeeDetails
from services.people_admin import PROFILE_CREATOR_LEVELS

EMPLOYEE = "employee"
MANAGER = "manager"
HR_ADMIN = "hr_admin"
PAYROLL_ADMIN = "payroll_admin"
SUPER_ADMIN = "super_admin"

_ADMIN_PERSONA = {
    security.ORGANIZATION_ADMIN: SUPER_ADMIN,
    security.HR_ADMIN: HR_ADMIN,
    security.PAYROLL_ADMIN: PAYROLL_ADMIN,
}


def direct_report_count(db, user_id, today: date | None = None) -> int:
    """Active employees whose reporting manager is ``user_id``."""
    today = today or date.today()
    return int(
        db.query(func.count(nc_EmployeeDetails.job_code))
        .filter(
            nc_EmployeeDetails.reporting_manager_user_id == user_id,
            or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None)),
            or_(
                nc_EmployeeDetails.last_working_date.is_(None),
                nc_EmployeeDetails.last_working_date >= today,
            ),
        )
        .scalar()
        or 0
    )


def resolve_personas(access_level: int, reports: int) -> list[str]:
    """Personas in display order, most specific first. Everyone is an employee."""
    personas = []
    admin = _ADMIN_PERSONA.get(access_level)
    if admin:
        personas.append(admin)
    if reports > 0 or access_level == security.RECRUITER:
        personas.append(MANAGER)
    personas.append(EMPLOYEE)
    return personas


def capabilities_for(access_level: int) -> dict:
    """Admin actions the shell may show. The server enforces each one again."""
    is_super = access_level == security.ORGANIZATION_ADMIN
    return {
        "create_employee_profile": access_level in PROFILE_CREATOR_LEVELS,
        "create_super_admin": is_super,
        "manage_roles": is_super,
        # QA #21: HR Admin raises removals, Super Admin approves (or removes directly).
        "remove_employee": access_level in PROFILE_CREATOR_LEVELS,
        "approve_removals": is_super,
    }


def workspace_for(user, db) -> dict:
    reports = direct_report_count(db, user.user_id)
    personas = resolve_personas(user.accessLevel, reports)
    return {
        "access": security.access_name(user.accessLevel),
        "personas": personas,
        "primary_persona": personas[0],
        "is_manager": MANAGER in personas,
        "direct_report_count": reports,
        "capabilities": capabilities_for(user.accessLevel),
    }
