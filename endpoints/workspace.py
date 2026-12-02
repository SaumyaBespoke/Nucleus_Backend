"""Shell endpoints: workspace, org chart, leave calendar and people admin.

Role rules are enforced here and in ``services.people_admin``:

* ``POST /hr/employees``          HR Admin or Super Admin; creates an Employee.
* ``POST /admin/super-admins``    Super Admin only.
* ``GET  /admin/users``           Super Admin only.
* ``PUT  /admin/users/{id}/role`` Super Admin only; never one's own role.
* ``GET  /org/chart``             every signed-in user, the same chart.
"""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy.orm import Session

import security
from database import get_db
from services import people_admin, people_removal
from services.leave.calendar_view import leave_calendar
from services.org_chart import org_chart
from services.profile_overview import own_profile_summary
from services.workspace import workspace_for

router = APIRouter()


class EmployeeProfileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    initial_password: str = Field(min_length=people_admin.MIN_PASSWORD_LENGTH, max_length=128)
    first_name: str = Field(min_length=1, max_length=50)
    middle_name: str | None = Field(default=None, max_length=50)
    last_name: str = Field(min_length=1, max_length=50)
    date_of_joining: date | None = None
    reporting_manager_user_id: uuid.UUID | None = None


class SuperAdminCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    initial_password: str = Field(min_length=people_admin.MIN_PASSWORD_LENGTH, max_length=128)
    first_name: str = Field(min_length=1, max_length=50)
    last_name: str = Field(min_length=1, max_length=50)


class RoleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_level: int


@router.get("/me/workspace")
def my_workspace(current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    user = security.get_request_user(current_user, db)
    return workspace_for(user, db)


@router.get("/me/profile")
def my_profile_overview(current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """The signed-in user's own profile overview. No bank, PAN or Aadhaar data."""
    security.get_request_user(current_user, db)
    return own_profile_summary(db, current_user)


@router.get("/org/chart")
def get_org_chart(current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """The whole organisation, identical for every role."""
    user = security.get_request_user(current_user, db)
    return org_chart(db, user)


@router.get("/leaves/calendar")
def get_leave_calendar(
    start: date = Query(...),
    end: date = Query(...),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    user = security.get_request_user(current_user, db)
    return leave_calendar(db, user, start, end)


@router.get("/admin/roles")
def list_roles(current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    people_admin.require_super_admin(current_user, db)
    return {"roles": people_admin.role_catalog()}


@router.get("/admin/users")
def list_users(
    search: str | None = Query(default=None, max_length=100),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    people_admin.require_super_admin(current_user, db)
    return {"users": people_admin.list_users(db, search=search), "roles": people_admin.role_catalog()}


@router.put("/admin/users/{user_id}/role")
def change_user_role(
    user_id: uuid.UUID,
    body: RoleChange,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    actor = people_admin.require_super_admin(current_user, db)
    try:
        result = people_admin.change_role(db, actor=actor, target_user_id=user_id, access_level=body.access_level)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/admin/super-admins", status_code=201)
def create_super_admin(
    body: SuperAdminCreate,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    actor = people_admin.require_super_admin(current_user, db)
    try:
        result = people_admin.create_super_admin(
            db,
            actor=actor,
            email=body.email,
            password=body.initial_password,
            first_name=body.first_name,
            last_name=body.last_name,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/hr/employees", status_code=201)
def create_employee_profile(
    body: EmployeeProfileCreate,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    actor = people_admin.require_profile_creator(current_user, db)
    try:
        result = people_admin.create_employee_profile(
            db,
            actor=actor,
            email=body.email,
            password=body.initial_password,
            first_name=body.first_name,
            middle_name=body.middle_name,
            last_name=body.last_name,
            date_of_joining=body.date_of_joining,
            reporting_manager_user_id=body.reporting_manager_user_id,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


# --- Employee removal with Super Admin approval (QA #21) ----------------------


class RemovalRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)
    last_working_date: date | None = None


class RemovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=500)


def _committed(db: Session, action):
    try:
        result = action()
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/hr/employees/{user_id}/removal-requests", status_code=201)
def request_employee_removal(
    user_id: uuid.UUID,
    body: RemovalRequestCreate,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """HR Admin raises a removal for Super Admin approval; a Super Admin removes at once."""
    return _committed(db, lambda: people_removal.request_removal(
        db, current_user=current_user, target_user_id=user_id,
        reason=body.reason, last_working_date=body.last_working_date,
    ))


@router.get("/hr/removal-requests")
def list_employee_removal_requests(
    status: str | None = Query(default="pending", pattern="^(pending|approved|rejected|cancelled)$"),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    return {"requests": people_removal.list_removal_requests(db, current_user=current_user, status=status)}


@router.post("/admin/removal-requests/{request_id}/approve")
def approve_employee_removal(
    request_id: uuid.UUID,
    body: RemovalDecision,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    return _committed(db, lambda: people_removal.approve_removal(
        db, current_user=current_user, request_id=request_id, note=body.note,
    ))


@router.post("/admin/removal-requests/{request_id}/reject")
def reject_employee_removal(
    request_id: uuid.UUID,
    body: RemovalDecision,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    return _committed(db, lambda: people_removal.reject_removal(
        db, current_user=current_user, request_id=request_id, note=body.note,
    ))
