"""Leave reads employee master data from nc_employee_details.

The scratch database is nucleus_alembic_scratch. These tests do not write
nucleus and do not change the employee columns they read.
"""

import itertools
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from database import get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.user import nc_user
from security import create_jwt_token
from services.leave.employment_service import read_own_employment
from services.leave.identity import resolve_reporting_manager

_CODES = itertools.count(510000)


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    return postgres_db


def _user(session, *, access_level: int = 1) -> nc_user:
    user = nc_user(
        user_code=next(_CODES),
        accessLevel=access_level,
        status=1,
        deleted=False,
    )
    session.add(user)
    session.flush()
    return user


def _employee(session, user, **values) -> nc_EmployeeDetails:
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Leave",
        deleted=False,
        **values,
    )
    session.add(employee)
    session.flush()
    return employee


def test_employment_read_uses_the_employee_row_and_does_not_write(db):
    manager = _user(db, access_level=3)
    employee_user = _user(db)
    other = _user(db, access_level=2)
    employee = _employee(
        db,
        employee_user,
        date_of_joining=date(2026, 1, 15),
        last_working_date=date(2026, 12, 31),
        reporting_manager_user_id=manager.user_id,
    )

    facts = read_own_employment(db, employee_user.user_id)

    assert facts.job_code == employee.job_code
    assert facts.date_of_joining == date(2026, 1, 15)
    assert facts.last_working_date == date(2026, 12, 31)
    assert facts.reporting_manager_user_id == manager.user_id
    assert facts.reporting_manager_user_id != other.user_id
    assert facts.active is True
    assert facts.user_status == 1
    assert resolve_reporting_manager(employee) == manager.user_id
    db.refresh(employee)
    assert employee.date_of_joining == date(2026, 1, 15)
    assert employee.reporting_manager_user_id == manager.user_id


def test_null_reporting_manager_stays_null(db):
    employee_user = _user(db, access_level=3)
    _user(db, access_level=2)
    employee = _employee(db, employee_user, date_of_joining=date(2026, 3, 1))

    facts = read_own_employment(db, employee_user.user_id)

    assert facts.reporting_manager_user_id is None
    assert employee.reporting_manager_user_id is None


def test_employment_route_returns_only_the_caller(db):
    manager = _user(db)
    caller = _user(db)
    stranger = _user(db)
    _employee(
        db,
        caller,
        date_of_joining=date(2026, 2, 1),
        reporting_manager_user_id=manager.user_id,
    )
    _employee(
        db,
        stranger,
        date_of_joining=date(2026, 4, 1),
        reporting_manager_user_id=caller.user_id,
    )

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    token = create_jwt_token("person@example.com", str(caller.user_id))
    try:
        with TestClient(app) as client:
            response = client.get(
                "/api/1.0/leaves/employment",
                headers={"Authorization": f"Bearer {token}"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["date_of_joining"] == "2026-02-01"
    assert body["reporting_manager_user_id"] == str(manager.user_id)
    assert body["date_of_joining"] != "2026-04-01"


def test_missing_employee_cannot_read_employment(db):
    outsider = _user(db, access_level=3)

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    token = create_jwt_token("admin@example.com", str(outsider.user_id))
    try:
        with TestClient(app) as client:
            response = client.get(
                "/api/1.0/leaves/employment",
                headers={"Authorization": f"Bearer {token}"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
