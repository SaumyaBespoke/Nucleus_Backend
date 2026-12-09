"""HTTP coverage for the Phase 13.4 leave routes.

Requests run through ``TestClient`` with ``get_db`` overridden to
``postgres_db``. That session is the scratch schema ``leave_ledger_it``.
The route commit releases only the session savepoint; the fixture rolls
the connection transaction back. ``DATABASE_URL`` is not used.
"""

import itertools
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from database import get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.leave_ledger import nc_leave_transaction
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.user import nc_user
from security import create_jwt_token
from services.leave.accrual_service import accrue_month

_CODES = itertools.count(370000)


def _future_monday(days_ahead: int = 14) -> date:
    """A Monday at least two weeks ahead, so requests are never refused as retroactive."""
    start = date.today() + timedelta(days=days_ahead)
    return start + timedelta(days=(7 - start.weekday()) % 7)


MONDAY = _future_monday()
YEAR = MONDAY.year  # balances are credited in the leave year of the requested day
JOINED = date(YEAR, 1, 1)
SEVEN = Decimal("7.0000")


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (
        nc_leave_outbox,
        nc_notification,
            nc_company_holiday,
    ):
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


@pytest.fixture
def policy(db):
    opened = nc_leave_policy(
        version_number=next(_CODES),
        effective_from=date(YEAR, 1, 1),
        leave_year_start_month=1,
        leave_year_start_day=1,
        saturday_is_weekend=True,
        sunday_is_weekend=True,
        retroactive_window_days=7,
    )
    db.add(opened)
    db.flush()
    specs = (
        ("EL", Decimal("24.0000"), "monthly", "month_end", True, Decimal("30.0000"), 1),
    )
    for code, entitlement, method, timing, carry, cap, sort_order in specs:
        db.add(
            nc_leave_type(
                leave_policy_id=opened.leave_policy_id,
                type_code=code,
                display_name=f"{code} leave",
                annual_entitlement=entitlement,
                credit_method=method,
                prorate_for_new_joiner=True,
                credit_timing=timing,
                allow_carry_forward=carry,
                carry_forward_cap=cap,
                expires_at_leave_year_end=True,
                is_paid=True,
                sort_order=sort_order,
            )
        )
    db.flush()
    return opened


def test_quantity_rejects_non_finite_decimals():
    from decimal import Decimal

    from pydantic import TypeAdapter, ValidationError

    from schemas.leave_common import Quantity

    adapter = TypeAdapter(Quantity)
    assert adapter.validate_python("1.0000") == Decimal("1.0000")
    assert adapter.validate_python(Decimal("1.5000")) == Decimal("1.5000")
    assert adapter.validate_python(2) == Decimal(2)
    for value in (
        "NaN",
        "nan",
        "Infinity",
        "-Infinity",
        "+Infinity",
        "sNaN",
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        1.5,
        True,
        False,
    ):
        with pytest.raises(ValidationError):
            adapter.validate_python(value)


def test_missing_and_invalid_tokens_are_rejected(client):
    missing = client.get("/api/1.0/leaves/balances")
    invalid = client.get(
        "/api/1.0/leaves/balances",
        headers={"Authorization": "Bearer not-a-token"},
    )

    assert missing.status_code in (401, 403)
    assert invalid.status_code == 401
    assert invalid.json()["status"] == "error"
    assert invalid.json()["code"] == "http_401"


def test_employee_history_is_private_and_quantities_stay_decimal_strings(client, db, policy):
    owner, _manager = _employee(db)
    other, _other_manager = _employee(db)
    _credit(db, owner)
    _credit(db, other)

    balances = client.get("/api/1.0/leaves/balances", headers=_auth(owner.user_id))
    applied = client.post(
        "/api/1.0/leaves/requests",
        headers=_auth(owner.user_id),
        json={
            "type_code": "EL",
            "start_date": MONDAY.isoformat(),
            "end_date": MONDAY.isoformat(),
            "portion": "full",
            "reason": "clinic",
        },
    )

    assert balances.status_code == 200
    assert balances.json()[0]["credited_quantity"] == "2"
    assert balances.json()[0]["available_quantity"] == "2"
    assert balances.json()[0]["type_code"] == "EL"
    assert "buckets" not in balances.json()[0]
    assert applied.status_code == 200
    body = applied.json()
    assert body["total_quantity"] == "1"
    assert body["sessions"][0]["quantity"] == "0.5"
    assert isinstance(body["total_quantity"], str)
    code = body["leave_request_code"]
    history = client.get("/api/1.0/leaves/requests", headers=_auth(owner.user_id))
    detail = client.get(f"/api/1.0/leaves/requests/{code}", headers=_auth(owner.user_id))
    hidden = client.get(f"/api/1.0/leaves/requests/{code}", headers=_auth(other.user_id))
    missing = client.get(
        f"/api/1.0/leaves/requests/{uuid.uuid4()}",
        headers=_auth(owner.user_id),
    )
    second = body["sessions"][1]["leave_request_day_id"]
    cancelled = client.post(
        f"/api/1.0/leaves/requests/{code}/cancellations",
        headers=_auth(owner.user_id),
        json={"session_ids": [second], "reason": "afternoon restored"},
    )

    assert [row["leave_request_code"] for row in history.json()] == [code]
    assert detail.status_code == 200
    assert {row["action_type"] for row in detail.json()["actions"]} == {"submit"}
    assert hidden.status_code == 404
    assert hidden.json()["message"] == "leave request does not exist"
    assert missing.status_code == 404
    assert missing.json()["message"] == "leave request does not exist"
    assert cancelled.status_code == 200
    assert cancelled.json()["sessions"][0]["quantity"] == "0.5"
    reviewer = _reviewer(db)
    employee_adjustment = client.post(
        "/api/1.0/leaves/adjustments",
        headers=_auth(owner.user_id),
        json={
            "job_code": str(owner.job_code),
            "type_code": "EL",
            "leave_year": YEAR,
            "quantity": "1.0000",
            "reason": "employee",
            "token": "employee-token",
            "credit_date": "2026-01-15",
        },
    )
    bad_quantity = client.post(
        "/api/1.0/leaves/adjustments",
        headers=_auth(reviewer.user_id),
        json={
            "job_code": str(owner.job_code),
            "type_code": "EL",
            "leave_year": YEAR,
            "quantity": 1.5,
            "reason": "float",
            "token": "float-token",
            "credit_date": "2026-01-15",
        },
    )
    assert employee_adjustment.status_code == 403
    assert bad_quantity.status_code == 422
    assert bad_quantity.json()["code"] == "validation_error"


def test_two_active_employee_rows_conflict(client, db, policy):
    user = _user(db)
    for _ in range(2):
        employee = nc_EmployeeDetails(
            employee_code=next(_CODES),
            user_id=user.user_id,
            first_name="Twin",
            deleted=False,
        )
        db.add(employee)
    db.flush()

    response = client.get("/api/1.0/leaves/balances", headers=_auth(user.user_id))

    assert response.status_code == 409
    assert response.json()["code"] == "http_409"


def test_manager_queue_uses_the_authenticated_approver(client, db, policy):
    employee, manager = _employee(db)
    stranger = _user(db, access_level=3)
    _credit(db, employee)
    applied = client.post(
        "/api/1.0/leaves/requests",
        headers=_auth(employee.user_id),
        json={
            "type_code": "EL",
            "start_date": MONDAY.isoformat(),
            "end_date": MONDAY.isoformat(),
            "portion": "first_half",
            "reason": "Testing retroactive leave request",
        },
    )
    code = applied.json()["leave_request_code"]

    queue = client.get("/api/1.0/leaves/approvals", headers=_auth(manager.user_id))
    other_queue = client.get("/api/1.0/leaves/approvals", headers=_auth(stranger.user_id))
    refused = client.post(
        f"/api/1.0/leaves/requests/{code}/decision",
        headers=_auth(stranger.user_id),
        json={"decision": "approve"},
    )
    approved = client.post(
        f"/api/1.0/leaves/requests/{code}/decision",
        headers=_auth(manager.user_id),
        json={"decision": "approve", "comment": "agreed"},
    )
    dates = client.post(
        f"/api/1.0/leaves/employees/{employee.job_code}/joining-date",
        headers=_auth(manager.user_id),
        json={"date_of_joining": "2026-02-01"},
    )

    assert applied.status_code == 200
    assert [row["leave_request_code"] for row in queue.json()] == [code]
    assert other_queue.json() == []
    assert refused.status_code == 403
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert approved.json()["actor_kind"] == "manager"
    assert dates.status_code == 403


def test_hr_dates_nulls_and_adjustment_replay(client, db, policy):
    reviewer = _reviewer(db)
    employee, manager = _employee(db)
    outsider = _user(db, access_level=3)
    _credit(db, employee)
    blocked = client.post(
        f"/api/1.0/leaves/employees/{employee.job_code}/employment-dates",
        headers=_auth(employee.user_id),
        json={"reporting_manager_user_id": str(manager.user_id)},
    )
    inactive = _reviewer(db)
    inactive.accessLevel = 1
    db.flush()
    inactive_call = client.get(
        "/api/1.0/leaves/reports/balances.csv",
        headers=_auth(inactive.user_id),
        params={"leave_year": YEAR},
    )
    level_call = client.get(
        "/api/1.0/leaves/reports/balances.csv",
        headers=_auth(outsider.user_id),
        params={"leave_year": YEAR},
    )
    joined = client.post(
        f"/api/1.0/leaves/employees/{employee.job_code}/joining-date",
        headers=_auth(reviewer.user_id),
        json={"date_of_joining": "2026-02-01"},
    )
    managed = client.post(
        f"/api/1.0/leaves/employees/{employee.job_code}/employment-dates",
        headers=_auth(reviewer.user_id),
        json={"reporting_manager_user_id": str(manager.user_id)},
    )
    cleared = client.post(
        f"/api/1.0/leaves/employees/{employee.job_code}/employment-dates",
        headers=_auth(reviewer.user_id),
        json={"reporting_manager_user_id": None},
    )
    omitted = client.post(
        f"/api/1.0/leaves/employees/{employee.job_code}/employment-dates",
        headers=_auth(reviewer.user_id),
        json={},
    )
    ordered = client.post(
        f"/api/1.0/leaves/employees/{employee.job_code}/employment-dates",
        headers=_auth(reviewer.user_id),
        json={"last_working_date": "2026-01-01"},
    )
    unknown = client.post(
        f"/api/1.0/leaves/employees/{uuid.uuid4()}/joining-date",
        headers=_auth(reviewer.user_id),
        json={"date_of_joining": "2026-02-01"},
    )
    token = f"token-{next(_CODES)}"
    payload = {
        "job_code": str(employee.job_code),
        "type_code": "EL",
        "leave_year": YEAR,
        "quantity": "1.0000",
        "reason": "correction",
        "token": token,
        "credit_date": "2026-06-01",
    }
    first = client.post(
        "/api/1.0/leaves/adjustments",
        headers=_auth(reviewer.user_id),
        json=payload,
    )
    second = client.post(
        "/api/1.0/leaves/adjustments",
        headers=_auth(reviewer.user_id),
        json=payload,
    )
    missing_credit = client.post(
        "/api/1.0/leaves/adjustments",
        headers=_auth(reviewer.user_id),
        json={
            "job_code": str(employee.job_code),
            "type_code": "EL",
            "leave_year": YEAR,
            "quantity": "1.0000",
            "reason": "missing date",
            "token": f"token-{next(_CODES)}",
        },
    )
    patch = client.patch(
        "/api/1.0/leaves/policy/current",
        headers=_auth(reviewer.user_id),
        json={"effective_from": "2027-01-01"},
    )

    assert blocked.status_code == 403
    assert inactive_call.status_code == 403
    assert level_call.status_code == 403
    assert "text/csv" not in level_call.headers["content-type"]
    assert level_call.json()["status"] == "error"
    assert joined.status_code == 200
    assert joined.json()["date_of_joining"] == "2026-02-01"
    assert joined.json()["last_working_date"] is None
    assert managed.json()["reporting_manager_user_id"] == str(manager.user_id)
    assert managed.json()["date_of_joining"] == "2026-02-01"
    assert managed.json()["last_working_date"] is None
    assert cleared.status_code == 200
    assert cleared.json()["reporting_manager_user_id"] is None
    assert cleared.json()["date_of_joining"] == "2026-02-01"
    assert omitted.status_code == 422
    assert ordered.status_code == 422
    assert unknown.status_code == 404
    assert first.status_code == 200
    assert first.json()["status"] == "posted"
    assert first.json()["quantity"] == "1"
    assert second.status_code == 200
    assert second.json()["status"] == "replayed"
    assert second.json()["leave_transaction_id"] == first.json()["leave_transaction_id"]
    assert missing_credit.status_code == 422
    assert patch.status_code == 422
    stored = db.scalar(
        select(func.count())
        .select_from(nc_leave_transaction)
        .where(nc_leave_transaction.idempotency_key == f"hr-adjustment:{token}")
    )
    assert stored == 1
    db.refresh(employee)
    assert employee.date_of_joining == date(2026, 2, 1)
    assert employee.last_working_date is None
    assert employee.reporting_manager_user_id is None


def test_notifications_belong_to_the_authenticated_recipient(client, db):
    owner = _user(db)
    other = _user(db)
    outbox = nc_leave_outbox(
        event_type="leave_approved",
        idempotency_key=f"notice-{next(_CODES)}",
        payload={"source": "api"},
        status="processed",
    )
    db.add(outbox)
    db.flush()
    own = nc_notification(
        outbox_id=outbox.outbox_id,
        recipient_user_id=owner.user_id,
        notification_type="leave_approved",
        title="Approved",
        body="Your leave was approved",
    )
    theirs = nc_notification(
        outbox_id=outbox.outbox_id,
        recipient_user_id=other.user_id,
        notification_type="leave_approved",
        title="Approved",
        body="Someone else's leave was approved",
    )
    db.add_all((own, theirs))
    db.flush()

    listed = client.get("/api/1.0/notifications", headers=_auth(owner.user_id))
    read = client.post(
        f"/api/1.0/notifications/{own.notification_id}/read",
        headers=_auth(owner.user_id),
    )
    hidden = client.post(
        f"/api/1.0/notifications/{theirs.notification_id}/read",
        headers=_auth(owner.user_id),
    )

    assert [
        row["notification_id"]
        for row in listed.json()["notifications"]
    ] == [str(own.notification_id)]
    assert read.status_code == 200
    assert read.json()["read_at"] is not None
    assert hidden.status_code == 404


def test_recipient_can_clear_own_notifications_only(client, db):
    owner = _user(db)
    other = _user(db)
    outbox = nc_leave_outbox(
        event_type="leave_approved",
        idempotency_key=f"notice-{next(_CODES)}",
        payload={"source": "api"},
        status="processed",
    )
    db.add(outbox)
    db.flush()
    rows = [
        nc_notification(
            recipient_user_id=owner.user_id,
            notification_type="leave_approved",
            title=f"Approved {i}",
            body="Your leave was approved",
        )
        for i in range(3)
    ]
    theirs = nc_notification(
        outbox_id=outbox.outbox_id,
        recipient_user_id=other.user_id,
        notification_type="leave_approved",
        title="Approved",
        body="Someone else's leave was approved",
    )
    db.add_all((*rows, theirs))
    db.flush()
    auth = _auth(owner.user_id)

    one = client.post(f"/api/1.0/notifications/{rows[0].notification_id}/clear", headers=auth)
    assert one.status_code == 200 and one.json()["cleared_count"] == 1
    listed = client.get("/api/1.0/notifications", headers=auth).json()
    assert str(rows[0].notification_id) not in {n["notification_id"] for n in listed["notifications"]}
    assert listed["total"] == 2 and listed["unread_count"] == 2

    assert client.post(f"/api/1.0/notifications/{theirs.notification_id}/clear", headers=auth).status_code == 404

    everything = client.post("/api/1.0/notifications/clear-all", headers=auth)
    assert everything.status_code == 200 and everything.json()["cleared_count"] == 2
    empty = client.get("/api/1.0/notifications", headers=auth).json()
    assert empty["notifications"] == [] and empty["unread_count"] == 0
    assert client.get("/api/1.0/notifications/unread-count", headers=auth).json()["unread_count"] == 0
    # The other recipient's inbox is untouched.
    assert client.get("/api/1.0/notifications", headers=_auth(other.user_id)).json()["total"] == 1


def test_invalid_request_fields_are_rejected_at_the_boundary(client, db):
    employee, _manager = _employee(db)
    response = client.post(
        "/api/1.0/leaves/requests",
        headers=_auth(employee.user_id),
        json={
            "type_code": "AL",
            "start_date": MONDAY.isoformat(),
            "end_date": MONDAY.isoformat(),
            "portion": "morning",
        },
    )
    year = client.get(
        "/api/1.0/leaves/requests",
        headers=_auth(employee.user_id),
        params={"leave_year": "1999"},
    )
    reject = client.post(
        f"/api/1.0/leaves/requests/{uuid.uuid4()}/decision",
        headers=_auth(employee.user_id),
        json={"decision": "reject"},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert year.status_code == 422
    assert reject.status_code == 422


def _auth(user_id: uuid.UUID) -> dict[str, str]:
    token = create_jwt_token("person@example.com", str(user_id))
    return {"Authorization": f"Bearer {token}"}


def _credit(session, employee: nc_EmployeeDetails) -> None:
    employee.date_of_joining = JOINED
    accrue_month(session, employee.job_code, date(YEAR, 1, 31), as_of=date(YEAR, 1, 31))


def _employee(session) -> tuple[nc_EmployeeDetails, nc_user]:
    user = _user(session)
    manager = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Api",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    employee.reporting_manager_user_id = manager.user_id
    employee.date_of_joining = JOINED
    return employee, manager


def _reviewer(session) -> nc_user:
    user = _user(session, access_level=5)
    session.flush()
    return user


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
