"""A manager's leave actions for direct reports, on nucleus_alembic_scratch."""

import itertools
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from database import get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import nc_leave_cancellation, nc_leave_request, nc_leave_request_action
from models.user import nc_user
from security import create_jwt_token
from services.leave.accrual_service import accrue_month
from services.leave.request_service import RequestError, RequestForbidden, RequestNotFound, submit_request
from services.leave.team_service import apply_for_report, cancel_for_report, list_team

_CODES = itertools.count(860000)
YEAR = 2026
MONDAY = date(2026, 3, 2)
TUESDAY = date(2026, 3, 3)


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (nc_leave_outbox, nc_notification, nc_company_holiday):
        model.__table__.create(connection, checkfirst=True)
    _policy(postgres_db)
    return postgres_db


def _at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 9, 0, tzinfo=timezone.utc)


def _policy(session):
    policy = nc_leave_policy(
        version_number=next(_CODES),
        effective_from=date(YEAR, 1, 1),
        leave_year_start_month=1,
        leave_year_start_day=1,
        saturday_is_weekend=True,
        sunday_is_weekend=True,
        retroactive_window_days=7,
    )
    session.add(policy)
    session.flush()
    session.add(
        nc_leave_type(
            leave_policy_id=policy.leave_policy_id,
            type_code="EL",
            display_name="Earned Leave",
            annual_entitlement=Decimal("24.0000"),
            credit_method="monthly",
            prorate_for_new_joiner=True,
            credit_timing="month_end",
            allow_carry_forward=True,
            carry_forward_cap=Decimal("30.0000"),
            expires_at_leave_year_end=True,
            is_paid=True,
            sort_order=1,
        )
    )
    session.flush()


def _person(session, name: str, manager: nc_user | None = None, *, credit: bool = True):
    code = next(_CODES)
    user = nc_user(user_code=code, accessLevel=1, status=1, deleted=False,
                   emailID=f"team-{code}@example.com", firstName=name, lastName="Test")
    session.add(user)
    session.flush()
    employee = nc_EmployeeDetails(
        employee_code=code,
        user_id=user.user_id,
        first_name=name,
        full_name=f"{name} Test",
        reporting_manager_user_id=None if manager is None else manager.user_id,
        deleted=False,
    )
    session.add(employee)
    session.flush()
    if credit:
        employee.date_of_joining = date(YEAR, 1, 1)
        accrue_month(session, employee.job_code, date(YEAR, 1, 31), as_of=date(YEAR, 1, 31))
        accrue_month(session, employee.job_code, date(YEAR, 2, 28), as_of=date(YEAR, 2, 28))
    return user, employee


def _apply(session, manager, report, **overrides):
    values = dict(
        manager_user_id=manager.user_id,
        employee_user_id=report.user_id,
        type_code="EL",
        start_date=MONDAY,
        end_date=MONDAY,
        portion="full",
        reason="Family function",
        submitted_at=_at(MONDAY),
    )
    values.update(overrides)
    return apply_for_report(session, **values)


def test_manager_applies_leave_for_a_report_and_it_is_approved(db):
    manager, _ = _person(db, "Mona", credit=False)
    report, employee = _person(db, "Ravi", manager)
    result = _apply(db, manager, report)
    assert result.status == "approved"
    request = db.get(nc_leave_request, result.leave_request_code)
    assert request.status == "approved"
    assert request.job_code == employee.job_code
    assert request.submitted_by_user_id == manager.user_id
    assert request.assigned_approver_user_id == manager.user_id
    actions = db.scalars(
        select(nc_leave_request_action).where(nc_leave_request_action.leave_request_code == request.leave_request_code)
    ).all()
    assert sorted((a.action_type, a.actor_kind, a.actor_user_id) for a in actions) == [
        ("approve", "manager", manager.user_id),
        ("submit", "manager", manager.user_id),
    ]


def test_manager_cannot_apply_for_someone_elses_report(db):
    manager, _ = _person(db, "Mona", credit=False)
    other_manager, _ = _person(db, "Omar", credit=False)
    stranger, _ = _person(db, "Sana", other_manager)
    with pytest.raises(RequestNotFound):
        _apply(db, manager, stranger)
    assert db.scalars(select(nc_leave_request).where(nc_leave_request.submitted_by_user_id == manager.user_id)).all() == []


def test_indirect_reports_and_self_are_refused(db):
    manager, _ = _person(db, "Mona")
    lead, _ = _person(db, "Lena", manager)
    indirect, _ = _person(db, "Ivan", lead)
    with pytest.raises(RequestNotFound):
        _apply(db, manager, indirect)
    with pytest.raises(RequestNotFound):
        _apply(db, manager, manager)


def test_manager_cannot_bypass_the_retroactive_window(db):
    manager, _ = _person(db, "Mona", credit=False)
    report, _ = _person(db, "Ravi", manager)
    with pytest.raises(RequestError):
        _apply(db, manager, report, submitted_at=_at(date(2026, 4, 1)))


def test_team_lists_only_direct_reports_with_balances_and_requests(db):
    manager, _ = _person(db, "Mona", credit=False)
    ravi, _ = _person(db, "Ravi", manager)
    _person(db, "Asha", manager)
    other_manager, _ = _person(db, "Omar", credit=False)
    _person(db, "Sana", other_manager)
    _apply(db, manager, ravi)
    team = list_team(db, manager_user_id=manager.user_id, leave_year=YEAR)
    assert [member.name for member in team] == ["Asha Test", "Ravi Test"]
    ravi_row = next(member for member in team if member.user_id == ravi.user_id)
    assert len(ravi_row.requests) == 1 and ravi_row.requests[0].status == "approved"
    assert ravi_row.balances and ravi_row.balances[0].type_code == "EL"
    # Someone with no reports simply has an empty team.
    assert list_team(db, manager_user_id=ravi.user_id, leave_year=YEAR) == ()


def test_manager_cancels_a_reports_pending_request(db):
    manager, _ = _person(db, "Mona", credit=False)
    report, _ = _person(db, "Ravi", manager)
    submitted = submit_request(db, member_id=report.user_id, type_code="EL", start_date=TUESDAY,
                               end_date=TUESDAY, portion="full", submitted_at=_at(MONDAY))
    result = cancel_for_report(
        db, manager_user_id=manager.user_id, leave_request_code=submitted.leave_request_code,
        session_ids=[s.leave_request_day_id for s in submitted.sessions], reason="Plans changed",
        as_of=MONDAY,
    )
    assert result.status == "cancelled"
    assert result.actor_kind == "manager"
    cancellation = db.get(nc_leave_cancellation, result.leave_cancellation_id)
    assert cancellation.requested_by_user_id == manager.user_id


def test_manager_cancels_approved_leave_only_before_it_starts(db):
    manager, _ = _person(db, "Mona", credit=False)
    report, _ = _person(db, "Ravi", manager)
    applied = _apply(db, manager, report, start_date=TUESDAY, end_date=TUESDAY)
    ids = [s.leave_request_day_id for s in applied.sessions]
    with pytest.raises(RequestForbidden):
        cancel_for_report(db, manager_user_id=manager.user_id, leave_request_code=applied.leave_request_code,
                          session_ids=ids, reason="Too late", as_of=TUESDAY)
    result = cancel_for_report(db, manager_user_id=manager.user_id, leave_request_code=applied.leave_request_code,
                               session_ids=ids, reason="Not needed", as_of=MONDAY)
    assert result.status == "cancelled"


def test_manager_cannot_cancel_another_teams_request(db):
    manager, _ = _person(db, "Mona", credit=False)
    other_manager, _ = _person(db, "Omar", credit=False)
    stranger, _ = _person(db, "Sana", other_manager)
    submitted = submit_request(db, member_id=stranger.user_id, type_code="EL", start_date=TUESDAY,
                               end_date=TUESDAY, portion="full", submitted_at=_at(MONDAY))
    with pytest.raises(RequestNotFound):
        cancel_for_report(db, manager_user_id=manager.user_id, leave_request_code=submitted.leave_request_code,
                          session_ids=[s.leave_request_day_id for s in submitted.sessions], reason="x", as_of=MONDAY)
    assert db.get(nc_leave_request, submitted.leave_request_code).status == "pending"


def test_api_refuses_a_non_report_and_lists_the_team(db):
    manager, _ = _person(db, "Mona", credit=False)
    report, _ = _person(db, "Ravi", manager)
    other_manager, _ = _person(db, "Omar", credit=False)
    stranger, _ = _person(db, "Sana", other_manager)

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {create_jwt_token(manager.emailID, str(manager.user_id))}"}
            refused = client.post("/api/1.0/leaves/team/requests", headers=headers, json={
                "employee_user_id": str(stranger.user_id), "type_code": "EL",
                "start_date": "2026-12-14", "end_date": "2026-12-14", "portion": "full",
            })
            assert refused.status_code == 404
            team = client.get("/api/1.0/leaves/team", headers=headers, params={"leave_year": YEAR})
            assert team.status_code == 200
            assert [member["user_id"] for member in team.json()] == [str(report.user_id)]
    finally:
        app.dependency_overrides.clear()
    assert uuid.UUID(str(report.user_id))
