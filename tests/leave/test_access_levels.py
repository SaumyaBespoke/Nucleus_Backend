"""Central access levels on nucleus_alembic_scratch.

Login labels, ``require_roles``, and one HR route are checked here.
The session is ``postgres_db``. ``DATABASE_URL`` is not used.
"""

import itertools
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text

from database import JWT_ALGORITHM, JWT_SECRET, get_db
from main import app
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday
from models.user import nc_user
from security import (
    ACCESS_ROLES,
    EMPLOYEE,
    HR_ADMIN,
    ORGANIZATION_ADMIN,
    PAYROLL_ADMIN,
    RECRUITER,
    access_name,
    create_jwt_token,
    hash_password,
    require_roles,
    verify_jwt_token,
)

_CODES = itertools.count(530000)


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (nc_company_holiday, nc_leave_outbox, nc_notification):
        model.__table__.create(connection, checkfirst=True)
    return postgres_db


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _user(session, *, access_level: int, deleted: bool = False) -> nc_user:
    code = next(_CODES)
    user = nc_user(
        user_code=code,
        accessLevel=access_level,
        emailID=f"access-{code}@example.com",
        password="not-used-for-token-checks",
        firstName="Access",
        lastName="Check",
        status=1,
        deleted=deleted,
    )
    session.add(user)
    session.flush()
    return user


def _token(user: nc_user) -> dict[str, str]:
    token = create_jwt_token(str(user.emailID), str(user.user_id))
    return {"Authorization": f"Bearer {token}"}


def test_login_labels_match_the_central_map():
    assert access_name(EMPLOYEE) == "user"
    assert access_name(RECRUITER) == "recruiter"
    assert access_name(ORGANIZATION_ADMIN) == "admin"
    assert access_name(HR_ADMIN) == "hr_admin"
    assert access_name(PAYROLL_ADMIN) == "payroll_admin"
    assert access_name(0) == "unsupported"
    assert access_name(99) == "unsupported"
    assert set(ACCESS_ROLES) == {1, 2, 3, 4, 5}


def test_login_returns_the_stored_label(client, db):
    labels = []
    for level in (1, 2, 3, 5, 4, 99):
        user = _user(db, access_level=level)
        user.password = hash_password("Access-check-1")
        db.flush()
        response = client.post(
            "/api/1.0/userlogin",
            json={
                "member_email": user.emailID,
                "member_password": "Access-check-1",
            },
        )
        assert response.status_code == 200, response.text
        labels.append(response.json()["access"])
        assert response.json()["member_id"] == str(user.user_id)

    assert labels == ["user", "recruiter", "admin", "hr_admin", "payroll_admin", "unsupported"]


def test_require_roles_reads_the_database_not_the_request(db):
    employee = _user(db, access_level=1)
    claimed = {
        "member_id": str(employee.user_id),
        "accessLevel": 5,
        "role": "hr_admin",
    }
    with pytest.raises(HTTPException) as caught:
        require_roles(claimed, db, (HR_ADMIN,))
    assert caught.value.status_code == 403
    assert caught.value.detail == "Access denied"

    employee.accessLevel = HR_ADMIN
    db.flush()
    resolved = require_roles(claimed, db, (HR_ADMIN,))
    assert resolved.user_id == employee.user_id

    for level in (1, 2, 3, 4, 0, 99):
        employee.accessLevel = level
        db.flush()
        with pytest.raises(HTTPException) as denied:
            require_roles(claimed, db, (HR_ADMIN,))
        assert denied.value.status_code == 403


def test_only_organization_admin_can_assign_known_levels(client, db):
    org_admin = _user(db, access_level=ORGANIZATION_ADMIN)
    employee = _user(db, access_level=EMPLOYEE)
    recruiter = _user(db, access_level=RECRUITER)
    hr_admin = _user(db, access_level=HR_ADMIN)
    unknown = _user(db, access_level=4)

    def _create(actor: nc_user, level: int):
        code = next(_CODES)
        return client.post(
            "/api/1.0/create-user",
            headers=_token(actor),
            json={
                "accessLevel": level,
                "member_email": f"created-{code}@example.com",
                "member_password": "Access-check-1",
                "firstName": "Created",
                "lastName": "Person",
                "status": 1,
            },
        )

    blocked = _create(employee, HR_ADMIN)
    assert blocked.status_code == 403, blocked.text
    assert _create(recruiter, HR_ADMIN).status_code == 403
    assert _create(hr_admin, EMPLOYEE).status_code == 403
    assert _create(unknown, HR_ADMIN).status_code == 403

    unsupported = _create(org_admin, 0)
    assert unsupported.status_code == 422, unsupported.text
    assert unsupported.json()["message"] == "unsupported access level"

    created_payroll = _create(org_admin, PAYROLL_ADMIN)
    assert created_payroll.status_code == 200, created_payroll.text
    stored_payroll = db.query(nc_user).filter(nc_user.user_id == created_payroll.json()["member_id"]).one()
    assert stored_payroll.accessLevel == PAYROLL_ADMIN

    created = _create(org_admin, HR_ADMIN)
    assert created.status_code == 200, created.text
    stored = db.query(nc_user).filter(nc_user.user_id == created.json()["member_id"]).one()
    assert stored.accessLevel == HR_ADMIN


def test_hr_report_requires_access_level_five(client, db):
    for level in (1, 2, 3, 4, 99):
        user = _user(db, access_level=level)
        response = client.get(
            "/api/1.0/leaves/reports/balances.csv",
            headers=_token(user),
            params={"leave_year": 2026},
        )
        assert response.status_code == 403, (level, response.text)

    deleted = _user(db, access_level=HR_ADMIN, deleted=True)
    deleted_response = client.get(
        "/api/1.0/leaves/reports/balances.csv",
        headers=_token(deleted),
        params={"leave_year": 2026},
    )
    assert deleted_response.status_code == 401
    assert deleted_response.json()["message"] == "account is not active"

    admin = _user(db, access_level=HR_ADMIN)
    allowed = client.get(
        "/api/1.0/leaves/reports/balances.csv",
        headers=_token(admin),
        params={"leave_year": 2026},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.headers["content-type"].startswith("text/csv")


def test_deleted_login_cannot_call_protected_routes(client, db):
    active = _user(db, access_level=EMPLOYEE)
    inactive_status = _user(db, access_level=EMPLOYEE)
    inactive_status.status = 2
    db.flush()
    deleted = _user(db, access_level=EMPLOYEE, deleted=True)
    null_deleted = _user(db, access_level=EMPLOYEE)
    null_deleted.deleted = None
    db.flush()

    active_response = client.get(
        "/api/1.0/leaves/balances",
        headers=_token(active),
        params={"leave_year": 2026},
    )
    status_response = client.get(
        "/api/1.0/leaves/balances",
        headers=_token(inactive_status),
        params={"leave_year": 2026},
    )
    assert active_response.status_code != 401
    assert status_response.status_code != 401

    for user in (deleted, null_deleted):
        response = client.get(
            "/api/1.0/leaves/balances",
            headers=_token(user),
            params={"leave_year": 2026},
        )
        assert response.status_code == 401
        assert response.json()["message"] == "account is not active"

    deleted.password = hash_password("Access-check-1")
    inactive_status.password = hash_password("Access-check-1")
    db.flush()
    refused = client.post(
        "/api/1.0/userlogin",
        json={
            "member_email": deleted.emailID,
            "member_password": "Access-check-1",
        },
    )
    allowed = client.post(
        "/api/1.0/userlogin",
        json={
            "member_email": inactive_status.emailID,
            "member_password": "Access-check-1",
        },
    )
    assert refused.status_code == 401
    assert refused.json()["message"] == "account is not active"
    assert "access_token" not in refused.json()
    assert allowed.status_code == 200
    assert allowed.json()["access"] == "user"


def test_require_roles_rejects_deleted_users_and_keeps_active_roles(db):
    recruiter = _user(db, access_level=RECRUITER)
    claimed = {"member_id": str(recruiter.user_id), "accessLevel": 5}
    resolved = require_roles(claimed, db, (RECRUITER, ORGANIZATION_ADMIN))
    assert resolved.user_id == recruiter.user_id

    recruiter.deleted = True
    db.flush()
    with pytest.raises(HTTPException) as caught:
        require_roles(claimed, db, (RECRUITER, ORGANIZATION_ADMIN))
    assert caught.value.status_code == 401
    assert caught.value.detail == "account is not active"

    admin = _user(db, access_level=ORGANIZATION_ADMIN, deleted=True)
    with pytest.raises(HTTPException) as admin_caught:
        require_roles({"member_id": str(admin.user_id)}, db, (ORGANIZATION_ADMIN,))
    assert admin_caught.value.status_code == 401


def test_organization_admin_can_change_another_users_access_level(client, db):
    admin = _user(db, access_level=ORGANIZATION_ADMIN)
    employee = _user(db, access_level=EMPLOYEE)
    recruiter = _user(db, access_level=RECRUITER)
    hr_admin = _user(db, access_level=HR_ADMIN)
    deleted_admin = _user(db, access_level=ORGANIZATION_ADMIN, deleted=True)
    deleted_target = _user(db, access_level=EMPLOYEE, deleted=True)
    missing = uuid.uuid4()

    def _update(actor: nc_user, target: uuid.UUID, level: int, extra: dict | None = None):
        body = {"accessLevel": level}
        if extra:
            body.update(extra)
        return client.put(
            f"/api/1.0/users/{target}/access-level",
            headers=_token(actor),
            json=body,
        )

    blocked = _update(employee, hr_admin.user_id, HR_ADMIN)
    assert blocked.status_code == 403
    assert _update(recruiter, employee.user_id, HR_ADMIN).status_code == 403
    assert _update(hr_admin, employee.user_id, ORGANIZATION_ADMIN).status_code == 403
    deleted_call = _update(deleted_admin, employee.user_id, HR_ADMIN)
    assert deleted_call.status_code == 401
    assert deleted_call.json()["message"] == "account is not active"

    own = _update(admin, admin.user_id, HR_ADMIN)
    assert own.status_code == 403
    assert own.json()["message"] == "cannot change your own access level"
    assert db.get(nc_user, admin.user_id).accessLevel == ORGANIZATION_ADMIN

    planted = _update(
        admin,
        employee.user_id,
        HR_ADMIN,
        {"actor_user_id": str(employee.user_id), "member_id": str(employee.user_id)},
    )
    assert planted.status_code == 422

    unsupported = _update(admin, employee.user_id, 0)
    assert unsupported.status_code == 422
    assert unsupported.json()["message"] == "unsupported access level"

    payroll_admin = _update(admin, employee.user_id, PAYROLL_ADMIN)
    assert payroll_admin.status_code == 200, payroll_admin.text
    assert payroll_admin.json()["accessLevel"] == PAYROLL_ADMIN
    assert payroll_admin.json()["access"] == "payroll_admin"
    assert _update(admin, deleted_target.user_id, HR_ADMIN).status_code == 404
    assert _update(admin, missing, HR_ADMIN).status_code == 404

    promoted = _update(admin, employee.user_id, HR_ADMIN)
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["accessLevel"] == HR_ADMIN
    assert promoted.json()["access"] == "hr_admin"
    assert promoted.json()["updated_by"] == str(admin.user_id)
    assert promoted.json()["member_id"] == str(employee.user_id)
    stored = db.get(nc_user, employee.user_id)
    assert stored.accessLevel == HR_ADMIN
    assert stored.updated_by == admin.user_id

    same = _update(admin, employee.user_id, HR_ADMIN)
    assert same.status_code == 200
    assert db.get(nc_user, employee.user_id).accessLevel == HR_ADMIN


def _hr_routes(code: uuid.UUID) -> tuple[tuple[str, str, dict | None], ...]:
    target = str(code)
    return (
        (
            "POST",
            "/api/1.0/leaves/requests/exceptions",
            {
                "job_code": target,
                "type_code": "EL",
                "start_date": "2026-03-02",
                "end_date": "2026-03-02",
                "portion": "full",
                "hr_exception_reason": "records were late",
            },
        ),
        ("POST", f"/api/1.0/leaves/requests/{target}/hr-decision", {"decision": "approve"}),
        ("POST", f"/api/1.0/leaves/requests/{target}/hr-reverse", {"reason": "correction"}),
        (
            "POST",
            f"/api/1.0/leaves/requests/{target}/hr-cancellations",
            {"session_ids": [target], "reason": "plans changed"},
        ),
        (
            "POST",
            "/api/1.0/leaves/policy-versions",
            {
                "effective_from": "2027-01-01",
                "entitlements": {"EL": "24.0000"},
                "saturday_is_weekend": True,
                "sunday_is_weekend": True,
            },
        ),
        ("PATCH", "/api/1.0/leaves/policy/current", {"approval_reminder_after_days": 7}),
        ("GET", "/api/1.0/leaves/holidays?year=2026", None),
        (
            "POST",
            "/api/1.0/leaves/holidays",
            {"holiday_date": "2026-01-26", "holiday_name": "Republic Day"},
        ),
        (
            "POST",
            f"/api/1.0/leaves/holidays/{target}/corrections",
            {
                "holiday_date": "2026-01-26",
                "holiday_name": "Republic Day",
                "correction_reason": "date moved",
            },
        ),
        (
            "POST",
            f"/api/1.0/leaves/employees/{target}/joining-date",
            {"date_of_joining": "2026-01-01"},
        ),
        (
            "POST",
            f"/api/1.0/leaves/employees/{target}/employment-dates",
            {"last_working_date": "2026-12-31"},
        ),
        (
            "POST",
            "/api/1.0/leaves/adjustments",
            {
                "job_code": target,
                "type_code": "EL",
                "leave_year": 2026,
                "quantity": "1.0000",
                "reason": "correction",
                "token": "coverage-token",
                "credit_date": "2026-06-01",
            },
        ),
        ("GET", "/api/1.0/leaves/reports/balances?leave_year=2026", None),
        ("GET", "/api/1.0/leaves/reports/requests?leave_year=2026", None),
        ("GET", "/api/1.0/leaves/reports/ledger?leave_year=2026", None),
        ("GET", "/api/1.0/leaves/reports/balances.csv?leave_year=2026", None),
        ("GET", "/api/1.0/leaves/reports/requests.csv?leave_year=2026", None),
        ("GET", "/api/1.0/leaves/reports/ledger.csv?leave_year=2026", None),
    )


def test_every_hr_route_checks_central_access_level(client, db):
    users = {level: _user(db, access_level=level) for level in (1, 2, 3, 4, 5, 99)}
    deleted_hr = _user(db, access_level=HR_ADMIN, deleted=True)
    deleted_admin = _user(db, access_level=ORGANIZATION_ADMIN, deleted=True)
    code = uuid.uuid4()
    routes = _hr_routes(code)

    def _call(actor: nc_user, method: str, path: str, body):
        kwargs = {"headers": _token(actor)}
        if body is not None:
            kwargs["json"] = body
        return client.request(method, path, **kwargs)

    for method, path, body in routes:
        for level in (1, 2, 3, 4, 99):
            response = _call(users[level], method, path, body)
            assert response.status_code == 403, (method, path, level, response.text)
        allowed = _call(users[5], method, path, body)
        assert allowed.status_code not in (401, 403), (method, path, allowed.text)
        for actor in (deleted_hr, deleted_admin):
            denied = _call(actor, method, path, body)
            assert denied.status_code == 401, (method, path, denied.text)
            assert denied.json()["message"] == "account is not active"


def test_invalid_and_expired_tokens_are_rejected():
    with pytest.raises(HTTPException) as invalid:
        verify_jwt_token("not-a-token")
    assert invalid.value.status_code == 401

    expired = jwt.encode(
        {
            "member_email": "expired@example.com",
            "member_id": str(uuid.uuid4()),
            "exp": datetime.now(timezone.utc) - timedelta(minutes=5),
        },
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    with pytest.raises(HTTPException) as caught:
        verify_jwt_token(expired)
    assert caught.value.status_code == 401
    assert caught.value.detail == "Token expired"
