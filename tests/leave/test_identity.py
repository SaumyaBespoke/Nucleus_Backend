"""Identity resolution on nucleus_alembic_scratch.

These tests use ``postgres_db``. That fixture reads ``TEST_DATABASE_URL``
only and checks ``current_database()`` before the test writes.
"""

import itertools
import uuid

import pytest
from sqlalchemy import text

from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_hr_reviewer
from models.user import nc_user
from services.leave.identity import (
    AmbiguousEmployee,
    EmployeeNotFound,
    is_active_hr_reviewer,
    resolve_active_employee,
    resolve_reporting_manager,
)

_CODES = itertools.count(90000)


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    nc_leave_hr_reviewer.__table__.create(connection, checkfirst=True)
    schemas = postgres_db.execute(
        text(
            "SELECT n.nspname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = 'nc_leave_hr_reviewer'"
        )
    ).scalars().all()
    assert schemas == ["leave_ledger_it"]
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


def _employee(session, user: nc_user, *, deleted: bool | None) -> nc_EmployeeDetails:
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Leave",
        deleted=deleted,
    )
    session.add(employee)
    session.flush()
    return employee


def _forbid_transaction_control(session) -> tuple[list[str], object, object]:
    calls: list[str] = []
    commit = session.commit
    rollback = session.rollback

    def _commit(*args, **kwargs):
        calls.append("commit")
        return commit(*args, **kwargs)

    def _rollback(*args, **kwargs):
        calls.append("rollback")
        return rollback(*args, **kwargs)

    session.commit = _commit
    session.rollback = _rollback
    return calls, commit, rollback


def test_no_matching_employee_is_not_found(db):
    user = _user(db)
    calls, commit, rollback = _forbid_transaction_control(db)
    try:
        with pytest.raises(EmployeeNotFound, match="No active employee") as caught:
            resolve_active_employee(db, user.user_id)
    finally:
        db.commit = commit
        db.rollback = rollback

    assert caught.value.status_code == 404
    assert calls == []


def test_one_active_employee_is_returned(db):
    user = _user(db)
    inactive = _employee(db, user, deleted=True)
    active = _employee(db, user, deleted=False)
    calls, commit, rollback = _forbid_transaction_control(db)
    try:
        resolved = resolve_active_employee(db, user.user_id)
    finally:
        db.commit = commit
        db.rollback = rollback

    assert calls == []
    assert resolved.job_code == active.job_code
    assert resolved.job_code != inactive.job_code
    assert resolved.user_id == user.user_id
    assert db.in_transaction()


def test_two_active_employees_conflict(db):
    user = _user(db)
    _employee(db, user, deleted=False)
    _employee(db, user, deleted=False)

    with pytest.raises(AmbiguousEmployee, match="Multiple active employee") as caught:
        resolve_active_employee(db, user.user_id)

    assert caught.value.status_code == 409


def test_null_deleted_is_not_active(db):
    user = _user(db)
    _employee(db, user, deleted=None)

    with pytest.raises(EmployeeNotFound) as caught:
        resolve_active_employee(db, user.user_id)
    assert caught.value.status_code == 404

    active = _employee(db, user, deleted=False)
    resolved = resolve_active_employee(db, user.user_id)

    assert resolved.job_code == active.job_code


def test_missing_reviewer_is_not_hr(db):
    results = []
    for level in (1, 2, 3):
        user = _user(db, access_level=level)
        results.append(is_active_hr_reviewer(db, user.user_id))

    assert results == [False, False, False]


def test_inactive_reviewer_is_not_hr(db):
    user = _user(db, access_level=1)
    db.add(
        nc_leave_hr_reviewer(
            user_id=user.user_id,
            is_active=False,
            created_by=user.user_id,
        )
    )
    db.flush()

    assert is_active_hr_reviewer(db, user.user_id) is False


def test_active_reviewer_is_hr(db):
    user = _user(db, access_level=1)
    db.add(nc_leave_hr_reviewer(user_id=user.user_id, is_active=True))
    db.flush()

    assert is_active_hr_reviewer(db, user.user_id) is True


def test_hr_result_ignores_access_level(db):
    user = _user(db, access_level=1)
    db.add(nc_leave_hr_reviewer(user_id=user.user_id, is_active=True))
    db.flush()

    results = []
    for level in (1, 2, 3):
        user.accessLevel = level
        db.flush()
        results.append(is_active_hr_reviewer(db, user.user_id))

    assert results == [True, True, True]

    reviewer = db.get(nc_leave_hr_reviewer, user.user_id)
    reviewer.is_active = False
    db.flush()
    inactive = []
    for level in (1, 2, 3):
        user.accessLevel = level
        db.flush()
        inactive.append(is_active_hr_reviewer(db, user.user_id))

    assert inactive == [False, False, False]


def test_null_reporting_manager_is_not_replaced(db):
    user = _user(db)
    employee = _employee(db, user, deleted=False)
    decoy = _user(db, access_level=2)
    employee.reporting_manager_user_id = None

    assert resolve_reporting_manager(employee) is None
    assert resolve_reporting_manager(employee) != decoy.user_id
    assert db.get(nc_user, decoy.user_id).user_id == decoy.user_id


def test_reporting_manager_is_the_stored_user_id(db):
    user = _user(db)
    employee = _employee(db, user, deleted=False)
    manager = _user(db)
    other = _user(db)
    column = nc_EmployeeDetails.__table__.c.reporting_manager_user_id
    assert column.nullable is True
    assert {
        f"{fk.column.table.name}.{fk.column.name}" for fk in column.foreign_keys
    } == {"nc_user.user_id"}
    employee.reporting_manager_user_id = manager.user_id
    db.flush()
    db.expire(employee)

    assert resolve_reporting_manager(employee) == manager.user_id
    assert resolve_reporting_manager(employee) != other.user_id
