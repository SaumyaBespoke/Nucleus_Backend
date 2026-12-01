"""One organisation chart, the same for every role.

Every signed-in user sees the whole organisation with the same fields:
name, role, work email, joining date, direct report count, whether the
person is on approved leave today and how many leave approvals are waiting
on them. Only ``is_viewer`` differs, to highlight the viewer's own card.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, or_

from models.employeeDetails import nc_EmployeeDetails
from models.leave_request import nc_leave_request, nc_leave_request_day
from models.user import nc_user
from services.people_admin import role_label


def _display_name(employee, user) -> str:
    name = (employee.full_name or "").strip()
    if not name:
        name = " ".join(p for p in (user.firstName, user.lastName) if p and p != "None").strip()
    return name or (user.emailID or "Unnamed")


def _walk(node: dict):
    yield node
    for child in node["reports"]:
        yield from _walk(child)


def org_chart(db, viewer, today: date | None = None) -> dict:
    today = today or date.today()
    rows = (
        db.query(nc_EmployeeDetails, nc_user)
        .join(nc_user, nc_user.user_id == nc_EmployeeDetails.user_id)
        .filter(
            nc_user.deleted.is_(False),
            or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None)),
            or_(nc_EmployeeDetails.last_working_date.is_(None), nc_EmployeeDetails.last_working_date >= today),
        )
        .all()
    )
    people = {user.user_id: (employee, user) for employee, user in rows}
    children: dict = {}
    for employee, user in rows:
        manager = employee.reporting_manager_user_id
        parent = manager if manager in people and manager != user.user_id else None
        children.setdefault(parent, []).append(user.user_id)

    pending = dict(
        db.query(nc_leave_request.assigned_approver_user_id, func.count())
        .filter(nc_leave_request.status == "pending", nc_leave_request.assigned_approver_user_id.isnot(None))
        .group_by(nc_leave_request.assigned_approver_user_id)
        .all()
    )
    job_to_user = {employee.job_code: user.user_id for employee, user in rows}
    on_leave_jobs = {
        job_code
        for (job_code,) in db.query(nc_leave_request_day.job_code)
        .join(nc_leave_request, nc_leave_request.leave_request_code == nc_leave_request_day.leave_request_code)
        .filter(
            nc_leave_request_day.leave_date == today,
            nc_leave_request_day.blocks_calendar.is_(True),
            nc_leave_request.status == "approved",
        )
        .all()
    }
    on_leave = {job_to_user[j] for j in on_leave_jobs if j in job_to_user}

    def build(user_id, seen: frozenset) -> dict:
        employee, user = people[user_id]
        reports = [r for r in children.get(user_id, []) if r not in seen]
        # The role a Super Admin assigned, exactly. Managing people is shown separately
        # (is_manager / direct_reports), so a role change is never hidden behind "Manager".
        role = role_label(user.accessLevel)
        node_seen = seen | {user_id}
        return {
            "user_id": str(user_id),
            "name": _display_name(employee, user),
            "email": user.emailID,
            "role": role,
            "date_of_joining": employee.date_of_joining.isoformat() if employee.date_of_joining else None,
            "direct_reports": len(reports),
            "is_manager": bool(reports),
            "pending_approvals": int(pending.get(user_id, 0)),
            "on_leave_today": user_id in on_leave,
            "is_viewer": user_id == viewer.user_id,
            "reports": sorted(
                (build(r, node_seen) for r in reports),
                key=lambda n: n["name"].lower(),
            ),
        }

    roots = [build(r, frozenset()) for r in children.get(None, [])]
    # A reporting loop (A reports to B, B to A) has no root; show such people too.
    reached = {node["user_id"] for root in roots for node in _walk(root)}
    for user_id in people:
        if str(user_id) not in reached:
            root = build(user_id, frozenset())
            roots.append(root)
            reached.update(node["user_id"] for node in _walk(root))
    roots.sort(key=lambda n: n["name"].lower())
    return {"scope": "organisation", "people_count": len(people), "roots": roots}
