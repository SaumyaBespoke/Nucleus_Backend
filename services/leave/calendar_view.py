"""Read-only leave calendar for the shell's Calendar page.

Everyone sees company holidays, the policy's weekend days and their own
pending and approved leave. Team leave is scoped by role:

* HR Admin and Super Admin: the whole organisation;
* a manager: their direct reports;
* everyone else: none.

Nothing here changes leave state.
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import HTTPException
from sqlalchemy import or_

import security
from models.employeeDetails import nc_EmployeeDetails
from models.leave_policy import nc_company_holiday, nc_leave_policy
from models.leave_request import nc_leave_request, nc_leave_request_day
from models.user import nc_user

MAX_RANGE_DAYS = 93
ORGANISATION_LEVELS = (security.HR_ADMIN, security.ORGANIZATION_ADMIN)


def _weekend_days(db, on: date) -> list[int]:
    policy = (
        db.query(nc_leave_policy)
        .filter(
            nc_leave_policy.effective_from <= on,
            or_(nc_leave_policy.effective_to.is_(None), nc_leave_policy.effective_to >= on),
        )
        .order_by(nc_leave_policy.effective_from.desc())
        .first()
    )
    if policy is None:
        return [5, 6]
    days = []
    if policy.saturday_is_weekend:
        days.append(5)
    if policy.sunday_is_weekend:
        days.append(6)
    return days


def _portion(sessions: set[str]) -> str:
    if sessions >= {"first_half", "second_half"}:
        return "full"
    return next(iter(sessions)) if sessions else "full"


def _leave_days(db, start: date, end: date, job_codes) -> list[tuple]:
    """(job_code, date, status, portion) for pending and approved leave."""
    if not job_codes:
        return []
    rows = (
        db.query(
            nc_leave_request_day.job_code,
            nc_leave_request_day.leave_date,
            nc_leave_request_day.session,
            nc_leave_request.status,
        )
        .join(nc_leave_request, nc_leave_request.leave_request_code == nc_leave_request_day.leave_request_code)
        .filter(
            nc_leave_request_day.job_code.in_(list(job_codes)),
            nc_leave_request_day.leave_date >= start,
            nc_leave_request_day.leave_date <= end,
            nc_leave_request_day.blocks_calendar.is_(True),
            nc_leave_request.status.in_(("pending", "approved")),
        )
        .all()
    )
    grouped: dict = {}
    for job_code, leave_date, session, status in rows:
        key = (job_code, leave_date)
        entry = grouped.setdefault(key, {"sessions": set(), "status": status})
        entry["sessions"].add(session)
        if status == "pending":
            entry["status"] = "pending"
    return sorted(
        (job, day, entry["status"], _portion(entry["sessions"])) for (job, day), entry in grouped.items()
    )


def leave_calendar(db, viewer, start: date, end: date, today: date | None = None) -> dict:
    if end < start:
        raise HTTPException(status_code=422, detail="end must be on or after start")
    if (end - start) > timedelta(days=MAX_RANGE_DAYS):
        raise HTTPException(status_code=422, detail=f"The range can be at most {MAX_RANGE_DAYS} days")
    today = today or date.today()

    holidays = (
        db.query(nc_company_holiday)
        .filter(
            nc_company_holiday.is_current.is_(True),
            nc_company_holiday.holiday_date >= start,
            nc_company_holiday.holiday_date <= end,
        )
        .order_by(nc_company_holiday.holiday_date)
        .all()
    )

    active = or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None))
    mine = [
        job
        for (job,) in db.query(nc_EmployeeDetails.job_code)
        .filter(nc_EmployeeDetails.user_id == viewer.user_id, active)
        .all()
    ]

    team_query = (
        db.query(nc_EmployeeDetails, nc_user)
        .join(nc_user, nc_user.user_id == nc_EmployeeDetails.user_id)
        .filter(
            active,
            nc_user.deleted.is_(False),
            nc_EmployeeDetails.user_id != viewer.user_id,
            or_(nc_EmployeeDetails.last_working_date.is_(None), nc_EmployeeDetails.last_working_date >= today),
        )
    )
    if viewer.accessLevel in ORGANISATION_LEVELS:
        scope = "organisation"
    else:
        team_query = team_query.filter(nc_EmployeeDetails.reporting_manager_user_id == viewer.user_id)
        scope = "direct_reports"
    team = team_query.all()
    if scope == "direct_reports" and not team:
        scope = None
    names = {
        employee.job_code: (employee.full_name or f"{user.firstName or ''} {user.lastName or ''}").strip()
        for employee, user in team
    }

    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "weekend_days": _weekend_days(db, start),
        "holidays": [{"date": h.holiday_date.isoformat(), "name": h.holiday_name} for h in holidays],
        "my_leave": [
            {"date": day.isoformat(), "status": status, "portion": portion}
            for _job, day, status, portion in _leave_days(db, start, end, mine)
        ],
        "team_scope": scope,
        "team_size": len(team),
        "team_leave": [
            {"date": day.isoformat(), "name": names.get(job, "Team member"), "status": status, "portion": portion}
            for job, day, status, portion in _leave_days(db, start, end, names.keys())
        ],
    }
