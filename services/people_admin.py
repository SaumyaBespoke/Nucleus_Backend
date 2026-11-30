"""People administration: employee profiles, Super Admins and roles.

Who may do what (enforced here, not in the UI):

* HR Admin and Super Admin create employee profiles. A profile created this
  way is always an Employee login; it never grants an admin role.
* Super Admin creates other Super Admins.
* Super Admin changes any other user's role (``security.assign_access_level``
  also refuses a change to one's own role, so a Super Admin always remains).

The actor is always the signed-in user resolved from the token. Request
bodies never name the actor.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, or_

import security
from models.employeeDetails import nc_EmployeeDetails
from models.user import nc_user

ROLE_LABELS = {
    security.ORGANIZATION_ADMIN: "Super Admin",
    security.HR_ADMIN: "HR Admin",
    security.PAYROLL_ADMIN: "Payroll Admin",
    security.RECRUITER: "Recruiter",
    security.EMPLOYEE: "Employee",
}
# Display order for role pickers: most privileged first.
ROLE_ORDER = (
    security.ORGANIZATION_ADMIN,
    security.HR_ADMIN,
    security.PAYROLL_ADMIN,
    security.RECRUITER,
    security.EMPLOYEE,
)
PROFILE_CREATOR_LEVELS = (security.HR_ADMIN, security.ORGANIZATION_ADMIN)
MIN_PASSWORD_LENGTH = 8


def role_label(access_level: int) -> str:
    return ROLE_LABELS.get(access_level, "Unsupported")


def role_catalog() -> list[dict]:
    return [
        {"access_level": level, "access": security.access_name(level), "label": ROLE_LABELS[level]}
        for level in ROLE_ORDER
    ]


def require_active(user, message: str = "Access denied"):
    if not security.account_is_active(user):
        raise HTTPException(status_code=403, detail=message)
    return user


def require_profile_creator(current_user: dict, db):
    """Return the active HR Admin or Super Admin making the request."""
    actor = security.require_roles(current_user, db, PROFILE_CREATOR_LEVELS)
    return require_active(actor)


def require_super_admin(current_user: dict, db):
    """Return the active Super Admin making the request."""
    actor = security.require_roles(current_user, db, (security.ORGANIZATION_ADMIN,))
    return require_active(actor)


def _normalised_email(email: str) -> str:
    return str(email).strip().lower()


def _email_taken(db, email: str) -> bool:
    return (
        db.query(nc_user.user_id)
        .filter(func.lower(nc_user.emailID) == _normalised_email(email), nc_user.deleted.is_(False))
        .first()
        is not None
    )


def _check_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"The initial password must be at least {MIN_PASSWORD_LENGTH} characters",
        )


def _new_login(db, *, actor, email: str, password: str, first_name: str, last_name: str, access_level: int):
    if access_level not in security.ACCESS_ROLES:
        raise HTTPException(status_code=422, detail="unsupported access level")
    _check_password(password)
    if _email_taken(db, email):
        raise HTTPException(status_code=409, detail="A user with this email already exists")
    login = nc_user(
        user_id=uuid.uuid4(),
        accessLevel=access_level,
        emailID=_normalised_email(email),
        password=security.hash_password(password),
        firstName=first_name.strip(),
        lastName=last_name.strip(),
        status=1,
        deleted=False,
        created_by=actor.user_id,
        created_at=datetime.now(timezone.utc),
    )
    db.add(login)
    db.flush()
    return login


def _active_manager(db, manager_user_id: uuid.UUID):
    manager = db.get(nc_user, manager_user_id)
    if manager is None or not security.account_is_active(manager):
        raise HTTPException(status_code=422, detail="The reporting manager is not an active user")
    return manager


def create_employee_profile(
    db,
    *,
    actor,
    email: str,
    password: str,
    first_name: str,
    middle_name: str | None,
    last_name: str,
    date_of_joining: date | None,
    reporting_manager_user_id: uuid.UUID | None,
) -> dict:
    """Create an Employee login and its employee profile in one transaction.

    The new login is always an Employee. Only a Super Admin can raise a role,
    through ``change_role``.
    """
    if reporting_manager_user_id is not None:
        _active_manager(db, reporting_manager_user_id)
    login = _new_login(
        db,
        actor=actor,
        email=email,
        password=password,
        first_name=first_name,
        last_name=last_name,
        access_level=security.EMPLOYEE,
    )
    parts = [p.strip() for p in (first_name, middle_name or "", last_name) if p and p.strip()]
    profile = nc_EmployeeDetails(
        user_id=login.user_id,
        first_name=first_name.strip(),
        middle_name=(middle_name or "").strip() or None,
        last_name=last_name.strip(),
        full_name=" ".join(parts),
        date_of_joining=date_of_joining,
        reporting_manager_user_id=reporting_manager_user_id,
        is_disabled=False,
        consent_given=False,
        deleted=False,
        created_by=actor.user_id,
    )
    db.add(profile)
    db.flush()
    return {
        "member_id": str(login.user_id),
        "email": login.emailID,
        "name": profile.full_name,
        "employee_code": profile.employee_code,
        "access": security.access_name(login.accessLevel),
        "role": role_label(login.accessLevel),
        "date_of_joining": profile.date_of_joining,
        "reporting_manager_user_id": None if reporting_manager_user_id is None else str(reporting_manager_user_id),
        "created_by": str(actor.user_id),
    }


def create_super_admin(db, *, actor, email: str, password: str, first_name: str, last_name: str) -> dict:
    """Create a new Super Admin login. The caller must already be a Super Admin."""
    if actor.accessLevel != security.ORGANIZATION_ADMIN:
        raise HTTPException(status_code=403, detail="Access denied")
    login = _new_login(
        db,
        actor=actor,
        email=email,
        password=password,
        first_name=first_name,
        last_name=last_name,
        access_level=security.ORGANIZATION_ADMIN,
    )
    return user_view(login)


def change_role(db, *, actor, target_user_id: uuid.UUID, access_level: int) -> dict:
    """Change another user's role. Super Admin only; never one's own role."""
    updated = security.assign_access_level(
        db,
        actor_user_id=actor.user_id,
        target_user_id=target_user_id,
        access_level=access_level,
    )
    return user_view(updated)


def user_view(user) -> dict:
    return {
        "member_id": str(user.user_id),
        "email": user.emailID,
        "first_name": user.firstName,
        "last_name": user.lastName,
        "access_level": user.accessLevel,
        "access": security.access_name(user.accessLevel),
        "role": role_label(user.accessLevel),
        "created_at": user.created_at,
    }


def list_users(db, *, search: str | None = None, limit: int = 200) -> list[dict]:
    """Every active login, for the Super Admin role manager."""
    query = db.query(nc_user).filter(nc_user.deleted.is_(False))
    if search:
        pattern = f"%{search.strip().lower()}%"
        query = query.filter(
            or_(
                func.lower(nc_user.emailID).like(pattern),
                func.lower(func.concat(nc_user.firstName, " ", nc_user.lastName)).like(pattern),
            )
        )
    rows = query.order_by(nc_user.firstName.asc(), nc_user.lastName.asc()).limit(limit).all()
    return [user_view(row) for row in rows]
