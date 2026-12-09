"""HR policy effective 1 September 2026: EL accrual, 60-day maximum, pending encashment,
HR Admin encashment marking, no-expiry year-end and daily approval reminders.

Runs on nucleus_alembic_scratch (schema ``leave_ledger_it``) inside the shared rolled-back
``postgres_db`` transaction.
"""

import itertools
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import security
from database import get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.leave_encashment import nc_leave_accrual_assessment, nc_leave_encashment
from models.leave_ledger import nc_leave_transaction
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import nc_leave_request
from models.user import nc_user
from security import create_jwt_token
from services.leave.accrual_service import accrue_month
from services.leave.adjustment_service import adjust_balance
from services.leave.decision_service import decide
from services.leave.el_position import el_position
from services.leave.encashment_service import (
    EncashmentConflict,
    EncashmentError,
    EncashmentForbidden,
    employee_encashment,
    mark_encashed,
    own_encashment,
    pending_encashments,
)
from services.leave.notice_service import insert_approval_reminder, plan_approval_reminders
from services.leave.quantities import capped_credit, employed_days_in_month, prorated_monthly_credit
from services.leave.request_service import submit_request
from services.leave.year_end_service import process_year_end

_CODES = itertools.count(470000)
IST = timezone(timedelta(hours=5, minutes=30))
D = Decimal


# --- fixtures ------------------------------------------------------------------------------------


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (nc_leave_outbox, nc_notification, nc_company_holiday):
        model.__table__.create(connection, checkfirst=True)
    return postgres_db


def _policy(db, year: int, *, expires: bool = False, reminder_days: int | None = 2) -> nc_leave_policy:
    policy = nc_leave_policy(
        version_number=next(_CODES), effective_from=date(year, 1, 1), leave_year_start_month=1,
        leave_year_start_day=1, saturday_is_weekend=True, sunday_is_weekend=True,
        retroactive_window_days=30, approval_reminder_after_days=reminder_days,
    )
    db.add(policy)
    db.flush()
    db.add(nc_leave_type(
        leave_policy_id=policy.leave_policy_id, type_code="EL", display_name="Earned Leave",
        annual_entitlement=D("24.0000"), credit_method="monthly", prorate_for_new_joiner=True,
        credit_timing="month_end", allow_carry_forward=True, carry_forward_cap=D("30.0000"),
        expires_at_leave_year_end=expires, is_paid=True, sort_order=1,
    ))
    db.flush()
    return policy


@pytest.fixture
def policy2026(db):
    return _policy(db, 2026)


def _user(db, level: int = security.EMPLOYEE, first: str = "Asha") -> nc_user:
    user = nc_user(user_code=next(_CODES), accessLevel=level, status=1, deleted=False, firstName=first,
                   lastName="Rao", emailID=f"{first.lower()}{next(_CODES)}@example.com")
    db.add(user)
    db.flush()
    return user


def _employee(db, joining=date(2026, 1, 1), last_working=None):
    login = _user(db)
    manager = _user(db, first="Meera")
    employee = nc_EmployeeDetails(employee_code=next(_CODES), user_id=login.user_id, first_name="Asha",
                                  last_name="Rao", full_name="Asha Rao", deleted=False,
                                  reporting_manager_user_id=manager.user_id)
    db.add(employee)
    db.flush()
    employee.date_of_joining = joining
    employee.last_working_date = last_working
    db.flush()
    return employee, login, manager


def _opening(db, hr: nc_user, employee, quantity: str, year: int = 2026) -> None:
    """An opening balance set by HR (how pre-go-live balances are entered)."""
    adjust_balance(db, actor_user_id=hr.user_id, job_code=employee.job_code, type_code="EL",
                   leave_year=year, quantity=D(quantity), reason="Opening balance",
                   token=uuid.uuid4().hex, credit_date=date(year, 8, 31))


def _use(db, employee, login, manager, start: date, end: date) -> None:
    submitted = submit_request(db, member_id=login.user_id, type_code="EL", start_date=start, end_date=end,
                               portion="full", submitted_at=datetime(2026, 11, 1, 9, tzinfo=timezone.utc))
    decide(db, leave_request_code=submitted.leave_request_code, actor_user_id=manager.user_id,
           actor_kind="manager", decision="approve")


def _position(db, employee):
    return el_position(db, employee.job_code)


# --- pure rules ------------------------------------------------------------------------------------


@pytest.mark.parametrize("month_end, joining, last_working, days, credit", [
    (date(2026, 10, 31), date(2026, 1, 1), None, 31, "2.0000"),          # full month
    (date(2026, 10, 31), date(2026, 10, 16), None, 16, "1.0323"),        # 2 x 16 / 31
    (date(2026, 10, 31), date(2026, 10, 1), None, 31, "2.0000"),         # joins on the first day
    (date(2026, 10, 31), date(2026, 10, 31), None, 1, "0.0645"),         # joins on the last day
    (date(2026, 11, 30), date(2026, 1, 1), date(2026, 11, 10), 10, "0.6667"),  # leaves on the 10th
    (date(2028, 2, 29), date(2028, 2, 15), None, 15, "1.0345"),          # leap February: 2 x 15 / 29
    (date(2026, 10, 31), date(2026, 11, 1), None, 0, "0.0000"),          # joins after the month
])
def test_pro_rata_days_and_credit(month_end, joining, last_working, days, credit):
    employed = employed_days_in_month(month_end, joining, last_working)
    assert employed == days
    if days:
        assert prorated_monthly_credit(employed, month_end.day) == D(credit)


def test_cap_rule():
    assert capped_credit(D("2.0000"), D("57.0000")) == D("2.0000")
    assert capped_credit(D("2.0000"), D("59.0000")) == D("1.0000")
    assert capped_credit(D("2.0000"), D("60.0000")) == D("0.0000")
    assert capped_credit(D("2.0000"), D("65.0000")) == D("0.0000")


# --- accrual ------------------------------------------------------------------------------------------


def _assessment(db, employee, period):
    return db.scalars(select(nc_leave_accrual_assessment).where(
        nc_leave_accrual_assessment.job_code == employee.job_code,
        nc_leave_accrual_assessment.accrual_period == period)).one_or_none()


def test_first_month_is_pro_rata_and_recorded(db, policy2026):
    employee, _, _ = _employee(db, joining=date(2026, 10, 16))
    outcome = accrue_month(db, employee.job_code, date(2026, 10, 31), as_of=date(2026, 11, 1))
    assert (outcome.status, outcome.quantity) == ("posted", D("1.0323"))
    decided = _assessment(db, employee, date(2026, 10, 31))
    assert (decided.employed_days, decided.days_in_month, decided.status) == (16, 31, "credited")
    assert decided.credited_quantity == D("1.0323") and decided.position_before == D("0")


def test_last_month_is_pro_rata(db, policy2026):
    employee, _, _ = _employee(db, joining=date(2026, 1, 1), last_working=date(2026, 11, 10))
    outcome = accrue_month(db, employee.job_code, date(2026, 11, 30), as_of=date(2026, 12, 1))
    assert outcome.quantity == D("0.6667")


def test_leap_year_february(db):
    _policy(db, 2028)
    employee, _, _ = _employee(db, joining=date(2028, 2, 15))
    outcome = accrue_month(db, employee.job_code, date(2028, 2, 29), as_of=date(2028, 3, 1))
    assert outcome.quantity == D("1.0345")


def test_reaching_and_staying_at_60(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, _, _ = _employee(db)
    _opening(db, hr, employee, "59")
    oct_ = accrue_month(db, employee.job_code, date(2026, 10, 31), as_of=date(2026, 11, 1))
    assert oct_.quantity == D("1.0000")                       # only up to 60
    nov = accrue_month(db, employee.job_code, date(2026, 11, 30), as_of=date(2026, 12, 1))
    assert nov.status == "skipped" and "60-day maximum" in nov.reason
    assert _assessment(db, employee, date(2026, 11, 30)).status == "at_maximum"
    assert _position(db, employee).position == D("60.0000")


def test_above_60_accrues_nothing_and_shows_pending(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, _, _ = _employee(db)
    _opening(db, hr, employee, "65")
    outcome = accrue_month(db, employee.job_code, date(2026, 10, 31), as_of=date(2026, 11, 1))
    assert outcome.status == "skipped"
    position = _position(db, employee)
    assert (position.position, position.pending_encashment) == (D("65.0000"), D("5.0000"))


def test_accrual_resumes_after_leave_brings_the_balance_below_60(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "60")
    assert accrue_month(db, employee.job_code, date(2026, 10, 31), as_of=date(2026, 11, 1)).status == "skipped"
    _use(db, employee, login, manager, date(2026, 11, 2), date(2026, 11, 4))   # 3 working days
    assert _position(db, employee).position == D("57.0000")
    # October was decided at the maximum: a rerun does not credit it retroactively.
    assert accrue_month(db, employee.job_code, date(2026, 10, 31), as_of=date(2026, 12, 1)).status == "skipped"
    assert accrue_month(db, employee.job_code, date(2026, 11, 30), as_of=date(2026, 12, 1)).quantity == D("2.0000")
    assert accrue_month(db, employee.job_code, date(2026, 12, 31), as_of=date(2027, 1, 1)).quantity == D("1.0000")
    assert _position(db, employee).position == D("60.0000")


def test_duplicate_runs_never_credit_twice(db, policy2026):
    employee, _, _ = _employee(db)
    first = accrue_month(db, employee.job_code, date(2026, 10, 31), as_of=date(2026, 11, 1))
    again = accrue_month(db, employee.job_code, date(2026, 10, 31), as_of=date(2026, 11, 2))
    assert (first.status, again.status) == ("posted", "replayed")
    assert again.leave_balance_bucket_id == first.leave_balance_bucket_id
    assert _position(db, employee).position == D("2.0000")
    assert db.scalar(select(text("count(*)")).select_from(nc_leave_accrual_assessment).where(
        nc_leave_accrual_assessment.job_code == employee.job_code)) == 1


def test_periods_before_september_2026_keep_the_original_rule(db, policy2026):
    joined = _employee(db, joining=date(2026, 8, 20))[0]
    outcome = accrue_month(db, joined.job_code, date(2026, 8, 31), as_of=date(2026, 9, 1))
    assert outcome.quantity == D("2.0000")                    # old rule: joining month in full
    assert _assessment(db, joined, date(2026, 8, 31)) is None  # history path untouched
    left = _employee(db, joining=date(2026, 1, 1), last_working=date(2026, 8, 20))[0]
    assert accrue_month(db, left.job_code, date(2026, 8, 31), as_of=date(2026, 9, 1)).status == "skipped"


# --- pending encashment and HR marking ------------------------------------------------------------------


def test_business_example_65_62_60(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "65")
    p = _position(db, employee)
    assert (p.position, p.maximum, p.pending_encashment) == (D("65.0000"), D("60.0000"), D("5.0000"))
    _use(db, employee, login, manager, date(2026, 11, 2), date(2026, 11, 4))   # 3 days
    p = _position(db, employee)
    assert (p.position, p.pending_encashment) == (D("62.0000"), D("2.0000"))
    _use(db, employee, login, manager, date(2026, 11, 9), date(2026, 11, 10))  # 2 days
    p = _position(db, employee)
    assert (p.position, p.pending_encashment) == (D("60.0000"), D("0.0000"))


def test_hr_admin_marks_the_full_pending_quantity(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, _ = _employee(db)
    _opening(db, hr, employee, "65")
    result = mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=D("5"),
                           expected_pending=D("5"), request_key="req-1", note="March 2027 salary")
    assert result.status == "posted"
    record = result.record
    assert (record.quantity, record.position_before, record.pending_before) == (D("5.0000"), D("65.0000"), D("5.0000"))
    assert (record.position_after, record.pending_after) == (D("60.0000"), D("0.0000"))
    assert record.actor_user_id == hr.user_id and record.created_at is not None
    assert (result.summary.pending_encashment, result.summary.encashed_total) == (D("0.0000"), D("5.0000"))
    rows = db.scalars(select(nc_leave_transaction).where(nc_leave_transaction.entry_type == "encashment",
        nc_leave_transaction.idempotency_key.like(f"leave-encashment:{record.leave_encashment_id}:%"))).all()
    assert sum(row.written_off_delta for row in rows) == D("5.0000")
    assert all(row.actor_kind == "hr" and row.actor_user_id == hr.user_id for row in rows)
    mine = own_encashment(db, employee.job_code)               # the employee sees the result
    assert mine.pending_encashment == D("0.0000") and [h.quantity for h in mine.history] == [D("5.0000")]
    with pytest.raises(EncashmentConflict, match="no pending encashment"):
        mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=D("1"),
                      expected_pending=D("0"), request_key="req-2")


def test_partial_encashment_and_history(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, _, _ = _employee(db)
    _opening(db, hr, employee, "65")
    mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=D("2"),
                  expected_pending=D("5"), request_key="p-1")
    assert _position(db, employee).pending_encashment == D("3.0000")
    with pytest.raises(EncashmentError, match="more than the pending"):
        mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=D("4"),
                      expected_pending=D("3"), request_key="p-2")
    mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=D("3"),
                  expected_pending=D("3"), request_key="p-3")
    summary = employee_encashment(db, actor_user_id=hr.user_id, job_code=employee.job_code)
    assert summary.pending_encashment == D("0.0000")
    assert sorted(h.quantity for h in summary.history) == [D("2.0000"), D("3.0000")]


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.RECRUITER, security.ORGANIZATION_ADMIN])
def test_only_hr_admin_can_mark_or_view_others(db, policy2026, level):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, _ = _employee(db)
    _opening(db, hr, employee, "65")
    actor = login if level == security.EMPLOYEE else _user(db, level, "Other")
    with pytest.raises(EncashmentForbidden):
        mark_encashed(db, actor_user_id=actor.user_id, job_code=employee.job_code, quantity=D("5"),
                      expected_pending=D("5"), request_key=f"forbidden-{level}")
    with pytest.raises(EncashmentForbidden):
        employee_encashment(db, actor_user_id=actor.user_id, job_code=employee.job_code)
    with pytest.raises(EncashmentForbidden):
        pending_encashments(db, actor_user_id=actor.user_id)
    assert _position(db, employee).pending_encashment == D("5.0000")


def test_duplicate_request_is_replayed_not_encashed_twice(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, _, _ = _employee(db)
    _opening(db, hr, employee, "65")
    first = mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=D("2"),
                          expected_pending=D("5"), request_key="dup")
    again = mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=D("2"),
                          expected_pending=D("5"), request_key="dup")
    assert (first.status, again.status) == ("posted", "replayed")
    assert again.record.leave_encashment_id == first.record.leave_encashment_id
    assert _position(db, employee).pending_encashment == D("3.0000")
    with pytest.raises(EncashmentConflict, match="different encashment"):
        mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=D("1"),
                      expected_pending=D("3"), request_key="dup")


def test_stale_confirmation_after_leave_use_is_refused(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "65")
    shown = employee_encashment(db, actor_user_id=hr.user_id, job_code=employee.job_code).pending_encashment
    _use(db, employee, login, manager, date(2026, 11, 2), date(2026, 11, 4))   # meanwhile: 3 days used
    with pytest.raises(EncashmentConflict, match="changed"):
        mark_encashed(db, actor_user_id=hr.user_id, job_code=employee.job_code, quantity=shown,
                      expected_pending=shown, request_key="stale")
    assert _position(db, employee).pending_encashment == D("2.0000")


def test_pending_list_for_hr(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    over, _, _ = _employee(db)
    under, _, _ = _employee(db)
    _opening(db, hr, over, "64.5")
    _opening(db, hr, under, "40")
    rows = {row.job_code: row for row in pending_encashments(db, actor_user_id=hr.user_id)}
    assert over.job_code in rows and under.job_code not in rows
    assert rows[over.job_code].pending_encashment == D("4.5000")
    assert rows[over.job_code].employee_code == over.employee_code


def test_encashment_never_touches_payroll():
    source = (Path(__file__).resolve().parents[2] / "services" / "leave" / "encashment_service.py").read_text(encoding="utf-8")
    code = source.split('"""', 2)[2]          # skip the module docstring
    assert "payroll" not in code.replace("POLICY_NOTE", "") .lower().replace("handled outside nucleus", "")
    assert "payslip" not in code.lower()


# --- year-end: carry everything, expire nothing ---------------------------------------------------------


def test_year_end_carries_the_whole_balance_without_expiry(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, _, _ = _employee(db)
    _opening(db, hr, employee, "65")
    outcome = process_year_end(db, job_code=employee.job_code, type_code="EL", leave_year=2026)
    assert (outcome.expired_quantity, outcome.carried_quantity) == (D("0.0000"), D("65.0000"))
    position = _position(db, employee)
    assert (position.position, position.pending_encashment) == (D("65.0000"), D("5.0000"))
    again = process_year_end(db, job_code=employee.job_code, type_code="EL", leave_year=2026)
    assert again.status == "replayed"


# --- approval reminders: 2 days, 11:00 IST, assigned approver, once per day ------------------------------


def _pending_request(db, submitted_at: datetime):
    employee, login, manager = _employee(db)
    hr = _user(db, security.HR_ADMIN, "Hema")
    _opening(db, hr, employee, "10")
    submitted = submit_request(db, member_id=login.user_id, type_code="EL", start_date=date(2026, 12, 14),
                               end_date=date(2026, 12, 14), portion="full", submitted_at=submitted_at,
                               reason="Family function")
    return submitted.leave_request_code, manager


def _due_codes(db, at: datetime):
    return {item.leave_request_code for item in plan_approval_reminders(db, at.date(), at=at)}


def test_reminder_threshold_at_11_ist(db, policy2026):
    run = datetime(2026, 12, 9, 11, 0, tzinfo=IST)
    early, _ = _pending_request(db, run - timedelta(days=2, minutes=1))    # pending 2 days and a minute
    exact, _ = _pending_request(db, run - timedelta(days=2))               # exactly 2 days
    late, _ = _pending_request(db, run - timedelta(days=2) + timedelta(minutes=1))  # one minute short
    due = _due_codes(db, run)
    assert early in due and exact in due and late not in due
    assert late in _due_codes(db, run + timedelta(days=1))                 # next day's 11:00 run


def test_reminder_goes_to_the_assigned_approver_once_per_day(db, policy2026):
    run = datetime(2026, 12, 9, 11, 0, tzinfo=IST)
    code, manager = _pending_request(db, run - timedelta(days=3))
    reminder = next(r for r in plan_approval_reminders(db, run.date(), at=run) if r.leave_request_code == code)
    assert insert_approval_reminder(db, reminder) == "posted"
    assert insert_approval_reminder(db, reminder) == "replayed"            # same daily cycle
    row = db.scalars(select(nc_leave_outbox).where(
        nc_leave_outbox.leave_request_code == code,
        nc_leave_outbox.event_type == "leave_approval_reminder")).one()
    assert row.payload["routed_to"] == "manager"
    assert row.payload["assigned_approver_user_id"] == str(manager.user_id)
    assert row.idempotency_key.endswith(":2026-12-09")


def test_resolved_requests_get_no_reminder(db, policy2026):
    run = datetime(2026, 12, 9, 11, 0, tzinfo=IST)
    code, manager = _pending_request(db, run - timedelta(days=3))
    decide(db, leave_request_code=code, actor_user_id=manager.user_id, actor_kind="manager", decision="approve")
    assert code not in _due_codes(db, run)


def test_reminder_uses_the_local_date_across_midnight_utc(db, policy2026):
    # 11:00 IST on 1 January is 05:30 UTC on 1 January; a run at 00:30 IST is still 31 Dec in UTC.
    run = datetime(2027, 1, 1, 0, 30, tzinfo=IST)
    code, _ = _pending_request(db, run - timedelta(days=2, hours=1))
    reminder = next(r for r in plan_approval_reminders(db, run.date(), at=run) if r.leave_request_code == code)
    assert reminder.run_date == date(2027, 1, 1)


# --- HTTP API ---------------------------------------------------------------------------------------------


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _auth(user: nc_user) -> dict:
    return {"Authorization": f"Bearer {create_jwt_token(str(user.emailID), str(user.user_id))}"}


def test_api_employee_and_hr_flow(db, client, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    recruiter = _user(db, security.RECRUITER, "Rita")
    employee, login, _ = _employee(db)
    _opening(db, hr, employee, "65")
    db.commit()

    mine = client.get("/api/1.0/leaves/encashment", headers=_auth(login))
    assert mine.status_code == 200, mine.text
    body = mine.json()
    assert (body["position"], body["maximum"], body["pending_encashment"]) == ("65", "60", "5")
    assert "outside Nucleus" in body["policy_note"]

    path = f"/api/1.0/leaves/encashments/{employee.job_code}"
    payload = {"quantity": "5", "expected_pending": "5", "request_key": "api-1"}
    for actor in (login, recruiter):
        assert client.post(path, json=payload, headers=_auth(actor)).status_code == 403
        assert client.get(path, headers=_auth(actor)).status_code == 403
        assert client.get("/api/1.0/leaves/encashments", headers=_auth(actor)).status_code == 403

    listed = client.get("/api/1.0/leaves/encashments", headers=_auth(hr))
    assert listed.status_code == 200 and any(row["job_code"] == str(employee.job_code) for row in listed.json())
    stale = client.post(path, json={**payload, "expected_pending": "4"}, headers=_auth(hr))
    assert stale.status_code == 409
    marked = client.post(path, json=payload, headers=_auth(hr))
    assert marked.status_code == 200, marked.text
    assert marked.json()["summary"]["pending_encashment"] == "0"
    assert client.post(path, json=payload, headers=_auth(hr)).json()["status"] == "replayed"
    after = client.get("/api/1.0/leaves/encashment", headers=_auth(login)).json()
    assert after["pending_encashment"] == "0" and after["history"][0]["quantity"] == "5"


# --- real row locks: concurrent encashment and leave approval (committed rows) ------------------------


def test_concurrent_encashment_and_leave_approval_are_serialised(postgres_engine):
    """Session A marks encashment without committing; B's encashment and a leave approval
    for the same employee must wait on A's row locks, and B is refused once A commits."""
    from sqlalchemy import delete
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import sessionmaker

    from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket

    year = 2031
    factory = sessionmaker(bind=postgres_engine)
    setup = factory()
    ids = {}
    try:
        assert setup.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
        for model in (nc_leave_outbox, nc_notification, nc_company_holiday):
            model.__table__.create(setup.connection(), checkfirst=True)
        policy = _policy(setup, year)
        hr = _user(setup, security.HR_ADMIN, "Hema")
        employee, login, manager = _employee(setup, joining=date(2030, 1, 1))
        _opening(setup, hr, employee, "65", year=year)
        request = submit_request(setup, member_id=login.user_id, type_code="EL", start_date=date(year, 9, 2),
                                 end_date=date(year, 9, 2), portion="full",
                                 submitted_at=datetime(year, 9, 1, 9, tzinfo=timezone.utc))
        setup.commit()
        ids = {"policy": policy.leave_policy_id, "job": employee.job_code, "hr": hr.user_id,
               "users": [hr.user_id, login.user_id, manager.user_id], "request": request.leave_request_code}
    finally:
        setup.close()

    first, second = factory(), factory()
    try:
        mark_encashed(first, actor_user_id=ids["hr"], job_code=ids["job"], quantity=D("5"),
                      expected_pending=D("5"), request_key="lock-a")          # holds the locks
        second.execute(text("SET lock_timeout = '700ms'"))
        with pytest.raises(OperationalError, match="lock timeout"):
            mark_encashed(second, actor_user_id=ids["hr"], job_code=ids["job"], quantity=D("5"),
                          expected_pending=D("5"), request_key="lock-b")
        second.rollback()
        second.execute(text("SET lock_timeout = '700ms'"))
        with pytest.raises(OperationalError, match="lock timeout"):
            decide(second, leave_request_code=ids["request"], actor_user_id=ids["users"][2],
                   actor_kind="manager", decision="approve")
        second.rollback()
        first.commit()
        with pytest.raises(EncashmentConflict):
            mark_encashed(second, actor_user_id=ids["hr"], job_code=ids["job"], quantity=D("5"),
                          expected_pending=D("5"), request_key="lock-b")
        second.rollback()
        assert el_position(second, ids["job"]).pending_encashment == D("0.0000")
    finally:
        first.close()
        second.close()
        cleanup = factory()
        try:
            from models.leave_ledger import nc_leave_allocation
            from models.leave_request import nc_leave_request_action, nc_leave_request_day

            buckets = list(cleanup.scalars(select(nc_leave_balance_bucket.leave_balance_bucket_id).where(
                nc_leave_balance_bucket.job_code == ids["job"])))
            cleanup.execute(delete(nc_leave_encashment).where(nc_leave_encashment.job_code == ids["job"]))
            cleanup.execute(delete(nc_leave_transaction).where(nc_leave_transaction.leave_balance_bucket_id.in_(buckets)))
            days = list(cleanup.scalars(select(nc_leave_request_day.leave_request_day_id).where(
                nc_leave_request_day.leave_request_code == ids["request"])))
            cleanup.execute(delete(nc_leave_allocation).where(nc_leave_allocation.leave_request_day_id.in_(days)))
            cleanup.execute(delete(nc_leave_request_action).where(nc_leave_request_action.leave_request_code == ids["request"]))
            cleanup.execute(delete(nc_leave_request_day).where(nc_leave_request_day.leave_request_code == ids["request"]))
            cleanup.execute(delete(nc_notification).where(nc_notification.recipient_user_id.in_(ids["users"])))
            cleanup.execute(delete(nc_leave_outbox).where(nc_leave_outbox.job_code == ids["job"]))
            cleanup.execute(delete(nc_leave_request).where(nc_leave_request.leave_request_code == ids["request"]))
            cleanup.execute(delete(nc_leave_balance_bucket).where(nc_leave_balance_bucket.job_code == ids["job"]))
            cleanup.execute(delete(nc_leave_balance).where(nc_leave_balance.job_code == ids["job"]))
            cleanup.execute(delete(nc_EmployeeDetails).where(nc_EmployeeDetails.job_code == ids["job"]))
            cleanup.execute(delete(nc_user).where(nc_user.user_id.in_(ids["users"])))
            cleanup.execute(delete(nc_leave_type).where(nc_leave_type.leave_policy_id == ids["policy"]))
            cleanup.execute(delete(nc_leave_policy).where(nc_leave_policy.leave_policy_id == ids["policy"]))
            cleanup.commit()
        finally:
            cleanup.close()


# --- year-end policy rollover: HR's 2027 policy if published, else a copy of 2026 ------------------------


def _policies_starting(db, year: int):
    return db.scalars(select(nc_leave_policy).where(nc_leave_policy.effective_from == date(year, 1, 1))).all()


def test_rollover_creates_2027_from_the_approved_2026_policy(db, policy2026):
    from services.leave.policy_service import ensure_year_policy

    before = {c: getattr(policy2026, c) for c in ("version_number", "effective_from", "approval_reminder_after_days",
                                                   "retroactive_window_days", "saturday_is_weekend")}
    result = ensure_year_policy(db, 2027)
    assert result.status == "created"
    (created,) = _policies_starting(db, 2027)
    assert created.leave_policy_id == result.leave_policy_id and created.created_by is None
    assert created.effective_to is None and policy2026.effective_to == date(2026, 12, 31)
    assert {c: getattr(policy2026, c) for c in before} == before          # history otherwise unchanged
    assert (created.approval_reminder_after_days, created.retroactive_window_days) == (2, 30)
    (el,) = db.scalars(select(nc_leave_type).where(nc_leave_type.leave_policy_id == created.leave_policy_id)).all()
    assert (el.type_code, el.annual_entitlement, el.allow_carry_forward, el.expires_at_leave_year_end) == (
        "EL", D("24.0000"), True, False)
    employee, _, _ = _employee(db)
    assert accrue_month(db, employee.job_code, date(2027, 1, 31), as_of=date(2027, 2, 1)).quantity == D("2.0000")


def test_rollover_keeps_an_hr_published_2027_policy(db, policy2026):
    from services.leave.policy_service import ensure_year_policy

    policy2026.effective_to = date(2026, 12, 31)                          # HR opened 2027 already
    db.flush()
    published = _policy(db, 2027, reminder_days=3)
    result = ensure_year_policy(db, 2027)
    assert (result.status, result.leave_policy_id) == ("existing", published.leave_policy_id)
    assert published.approval_reminder_after_days == 3                     # HR's rules untouched
    assert len(_policies_starting(db, 2027)) == 1


def test_year_end_rerun_creates_no_duplicate_policy_or_carry(db, policy2026):
    from services.leave.policy_service import ensure_year_policy

    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, _, _ = _employee(db)
    _opening(db, hr, employee, "65")
    first = ensure_year_policy(db, 2027)
    process_year_end(db, job_code=employee.job_code, type_code="EL", leave_year=2026)
    again = ensure_year_policy(db, 2027)
    replay = process_year_end(db, job_code=employee.job_code, type_code="EL", leave_year=2026)
    assert (first.status, again.status, replay.status) == ("created", "existing", "replayed")
    assert again.leave_policy_id == first.leave_policy_id and len(_policies_starting(db, 2027)) == 1
    carries = db.scalars(select(nc_leave_transaction).where(
        nc_leave_transaction.entry_type == "carry_forward_in",
        nc_leave_transaction.idempotency_key.like("carry-in:%:2027"))).all()
    assert sum(row.credited_delta for row in carries) == D("65.0000")
    position = _position(db, employee)
    assert (position.position, position.pending_encashment) == (D("65.0000"), D("5.0000"))
    # The 60-day cap still holds in the new year: January accrues nothing above 60.
    assert accrue_month(db, employee.job_code, date(2027, 1, 31), as_of=date(2027, 2, 1)).status == "skipped"


def test_rollover_refuses_a_closing_policy_that_expires_leave(db):
    from services.leave.policy_service import PolicyConflict, ensure_year_policy

    expiring = _policy(db, 2026, expires=True)
    with pytest.raises(PolicyConflict, match="expire or forfeit"):
        ensure_year_policy(db, 2027)
    assert _policies_starting(db, 2027) == [] and expiring.effective_to is None


def test_rollover_refuses_an_hr_policy_that_expires_leave(db, policy2026):
    from services.leave.policy_service import PolicyConflict, ensure_year_policy

    policy2026.effective_to = date(2026, 12, 31)
    db.flush()
    _policy(db, 2027, expires=True)
    with pytest.raises(PolicyConflict, match="The 2027 leave policy would expire"):
        ensure_year_policy(db, 2027)


# --- days released after year-end are carried forward, never forfeited ---------------------------------


def _el_rows(db, employee):
    from models.leave_balance import nc_leave_balance

    return {row.leave_year: row for row in db.scalars(select(nc_leave_balance).where(
        nc_leave_balance.job_code == employee.job_code, nc_leave_balance.type_code == "EL")).all()}


def _expired_total(db, employee):
    return sum((row.expired_quantity for row in _el_rows(db, employee).values()), D("0"))


def _close(db, employee, year):
    from services.leave.policy_service import ensure_year_policy

    ensure_year_policy(db, year + 1)
    process_year_end(db, job_code=employee.job_code, type_code="EL", leave_year=year)


def _dec31_request(db, employee, login, *, approve_with=None):
    submitted = submit_request(db, member_id=login.user_id, type_code="EL", start_date=date(2026, 12, 31),
                               end_date=date(2026, 12, 31), portion="full",
                               submitted_at=datetime(2026, 12, 20, 9, tzinfo=timezone.utc))
    if approve_with is not None:
        decide(db, leave_request_code=submitted.leave_request_code, actor_user_id=approve_with.user_id,
               actor_kind="manager", decision="approve")
    return submitted


def _late_carry_buckets(db, employee):
    from models.leave_balance import nc_leave_balance_bucket

    return db.scalars(select(nc_leave_balance_bucket).where(
        nc_leave_balance_bucket.job_code == employee.job_code,
        nc_leave_balance_bucket.idempotency_key.like("late-carry:%"))).all()


def test_pending_request_rejected_after_year_end_is_carried_not_expired(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "10")
    request = _dec31_request(db, employee, login)
    _close(db, employee, 2026)                                   # 9 carried, 1 still reserved in 2026
    assert _el_rows(db, employee)[2027].available_quantity == D("9.0000")
    decide(db, leave_request_code=request.leave_request_code, actor_user_id=manager.user_id,
           actor_kind="manager", decision="reject", reason="Team cover needed")
    rows = _el_rows(db, employee)
    assert (rows[2026].available_quantity, rows[2027].available_quantity) == (D("0.0000"), D("10.0000"))
    assert _expired_total(db, employee) == D("0")
    assert _position(db, employee).position == D("10.0000")
    late = _late_carry_buckets(db, employee)                     # one per half-day session
    assert {(b.leave_year, b.credit_date) for b in late} == {(2027, date(2027, 1, 1))}
    assert sum(b.original_quantity for b in late) == D("1.0000")


def test_approved_leave_reversed_by_hr_after_year_end_is_carried(db, policy2026):
    from services.leave.decision_service import reverse_approval

    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "10")
    request = _dec31_request(db, employee, login, approve_with=manager)
    _close(db, employee, 2026)
    assert _position(db, employee).position == D("9.0000")
    reverse_approval(db, leave_request_code=request.leave_request_code, actor_user_id=hr.user_id,
                     reason="Worked that day")
    assert _position(db, employee).position == D("10.0000")
    assert _el_rows(db, employee)[2027].available_quantity == D("10.0000")
    assert _expired_total(db, employee) == D("0")


def test_approved_leave_cancelled_by_hr_after_year_end_is_carried(db, policy2026):
    from services.leave.request_service import cancel_hr

    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "10")
    request = _dec31_request(db, employee, login, approve_with=manager)
    _close(db, employee, 2026)
    cancel_hr(db, leave_request_code=request.leave_request_code, actor_user_id=hr.user_id,
              session_ids=[day.leave_request_day_id for day in request.sessions], reason="Recorded in error",
              as_of=date(2027, 1, 5))
    assert _position(db, employee).position == D("10.0000")
    assert _el_rows(db, employee)[2027].available_quantity == D("10.0000")
    assert _expired_total(db, employee) == D("0")


def test_release_two_years_later_reaches_the_first_open_year(db, policy2026):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "10")
    request = _dec31_request(db, employee, login)
    _close(db, employee, 2026)
    _close(db, employee, 2027)                                   # 2027 closed too
    decide(db, leave_request_code=request.leave_request_code, actor_user_id=manager.user_id,
           actor_kind="manager", decision="reject", reason="Team cover needed")
    rows = _el_rows(db, employee)
    assert rows[2028].available_quantity == D("10.0000")
    assert rows[2027].available_quantity == D("0.0000")
    assert _expired_total(db, employee) == D("0")
    late = _late_carry_buckets(db, employee)
    assert {b.leave_year for b in late} == {2027, 2028}
    assert sum(b.original_quantity for b in late if b.leave_year == 2028) == D("1.0000")


def test_late_carry_replays_without_duplicates(db, policy2026):
    from models.leave_balance import nc_leave_balance_bucket
    from services.leave.year_end_service import carry_released_quantity

    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "10")
    request = _dec31_request(db, employee, login)
    _close(db, employee, 2026)
    decide(db, leave_request_code=request.leave_request_code, actor_user_id=manager.user_id,
           actor_kind="manager", decision="reject", reason="Team cover needed")
    releases = db.scalars(select(nc_leave_transaction).where(
        nc_leave_transaction.entry_type == "reservation_release",
        nc_leave_transaction.leave_request_code == request.leave_request_code)).all()
    before = len(_late_carry_buckets(db, employee))
    for release in releases:                                     # replay every release's carry
        source = db.get(nc_leave_balance_bucket, release.leave_balance_bucket_id)
        carry_released_quantity(db, source, -release.reserved_delta, release.leave_transaction_id)
    assert len(_late_carry_buckets(db, employee)) == before == len(releases)
    assert _position(db, employee).position == D("10.0000")


def test_an_expiring_leave_type_still_expires_released_days(db):
    policy = _policy(db, 2026, expires=True)                     # old-style policy row
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "10")
    request = _dec31_request(db, employee, login)
    process_year_end(db, job_code=employee.job_code, type_code="EL", leave_year=2026)
    decide(db, leave_request_code=request.leave_request_code, actor_user_id=manager.user_id,
           actor_kind="manager", decision="reject", reason="Team cover needed")
    assert _expired_total(db, employee) == D("1.0000") and _late_carry_buckets(db, employee) == []
    assert policy.effective_to is None
