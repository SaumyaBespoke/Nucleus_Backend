"""QA #22 #23 #24 #27: HR Admin / Super Admin actions from chat.

Each confirm handler is run against nucleus_alembic_scratch inside the shared
rolled-back transaction, the same way the confirmation consumer calls it.
"""

import json
import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

import security
from models.contactinfo import nc_ContactDetails
from models.employeeDetails import nc_EmployeeDetails
from models.jobDetails import nc_job_role
from models.leave_policy import nc_company_holiday
from models.user import nc_user
from services.ai.hr.mutations import (
    add_company_holiday,
    adjust_leave_balance,
    create_employee,
    update_employee_details,
)
from services.ai.hr.tools import find_employees, hr_tools
from services.leave.balance_service import get_balance
from tests.leave.test_reads import YEAR, _CODES, _credit, db, open_policy  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def extra_tables(db):
    connection = db.connection()
    from models.client import nc_client
    from models.project import nc_project
    from models.profileChange import nc_ProfileChange

    for model in (nc_client, nc_project, nc_job_role, nc_ContactDetails, nc_ProfileChange):
        model.__table__.create(connection, checkfirst=True)


def _login(db, access, first="Priya", last="Sharma"):
    row = nc_user(
        user_code=next(_CODES),
        firstName=first,
        lastName=last,
        emailID=f"{first.lower()}.{next(_CODES)}@example.test",
        accessLevel=access,
        status=1,
        deleted=False,
    )
    db.add(row)
    db.flush()
    return row


def _employee(db, first="Diya", last="Patel"):
    login = _login(db, security.EMPLOYEE, first, last)
    row = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=login.user_id,
        first_name=first,
        last_name=last,
        full_name=f"{first} {last}",
        blood_group="A+",
        marital_status="Single",
        deleted=False,
    )
    db.add(row)
    db.flush()
    return row, login


def _names(user, db):
    return {t.name for t in hr_tools({"member_id": str(user.user_id)}, db)}


def test_tools_are_bound_by_role(db):
    hr = _login(db, security.HR_ADMIN)
    super_admin = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    employee = _login(db, security.EMPLOYEE, "Kabir", "Rao")
    payroll = _login(db, security.PAYROLL_ADMIN, "Rahul", "Verma")

    everything = {
        "find_employee", "propose_create_employee", "propose_update_employee_details",
        "propose_add_holiday", "propose_add_holidays", "propose_correct_holiday", "propose_remove_holiday",
        "propose_leave_balance_adjustment",
        "propose_employee_removal", "list_removal_requests", "propose_leave_encashment",
    }
    assert _names(hr, db) == everything
    # Super Admin manages people and approves removals; holidays, leave balances and encashment
    # stay with HR.
    assert _names(super_admin, db) == {
        "find_employee", "propose_create_employee", "propose_update_employee_details",
        "propose_employee_removal", "list_removal_requests", "propose_approve_removal", "propose_reject_removal",
    }
    assert _names(employee, db) == set()
    assert _names(payroll, db) == set()


def test_find_employee_by_name_email_or_code(db):
    diya, login = _employee(db)
    by_name = find_employees(db, "diya pat")
    assert [m["job_code"] for m in by_name] == [str(diya.job_code)]
    assert by_name[0]["user_id"] == str(login.user_id)
    assert find_employees(db, login.emailID)[0]["name"] == "Diya Patel"
    assert find_employees(db, str(diya.employee_code))[0]["employee_code"] == diya.employee_code
    assert find_employees(db, "nobody-here") == []


def test_add_holiday_and_refuse_a_duplicate_date(db):
    hr = _login(db, security.HR_ADMIN)
    result = add_company_holiday(db, hr.user_id, {"holiday_date": "2026-12-31", "holiday_name": "Year End"})
    assert result["hr_action"] == "holiday_added"
    row = db.query(nc_company_holiday).filter(nc_company_holiday.holiday_date == date(2026, 12, 31)).one()
    assert row.holiday_name == "Year End" and row.is_current

    tools = {t.name: t for t in hr_tools({"member_id": str(hr.user_id)}, db)}
    duplicate = json.loads(tools["propose_add_holiday"].invoke({"holiday_date": "2026-12-31", "holiday_name": "Again"}))
    assert "already a holiday" in duplicate["error"]


def test_create_employee_sets_no_visible_password(db):
    hr = _login(db, security.HR_ADMIN)
    boss = _login(db, security.EMPLOYEE, "Arjun", "Mehta")
    result = create_employee(db, hr.user_id, {
        "first_name": "Neha", "middle_name": None, "last_name": "Joshi",
        "email": "neha.joshi@example.com", "date_of_joining": "2026-12-14",
        "reporting_manager_user_id": str(boss.user_id), "reporting_manager_name": "Arjun Mehta",
    })
    assert result["hr_action"] == "employee_created"
    assert result["details"]["role"] == "Employee"
    assert "password" not in json.dumps(result).lower()
    login = db.query(nc_user).filter(nc_user.emailID == "neha.joshi@example.com").one()
    assert login.accessLevel == security.EMPLOYEE and login.password  # random hash stored
    profile = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == login.user_id).one()
    assert profile.reporting_manager_user_id == boss.user_id

    # The same email cannot be proposed twice.
    tools = {t.name: t for t in hr_tools({"member_id": str(hr.user_id)}, db)}
    again = json.loads(tools["propose_create_employee"].invoke(
        {"first_name": "N", "last_name": "J", "email": "neha.joshi@example.com"}))
    assert "already exists" in again["error"]


def test_hr_edits_another_employees_details(db):
    hr = _login(db, security.HR_ADMIN)
    diya, _ = _employee(db)
    db.add(nc_ContactDetails(employee_code=diya.employee_code, job_code=diya.job_code,
                             mobile_number="9800012222", deleted=False))
    db.flush()
    result = update_employee_details(db, hr.user_id, {
        "job_code": str(diya.job_code),
        "changes": {"bloodGroup": "O+", "mobile_number": "9876543210"},
    })
    assert result["hr_action"] == "employee_updated"
    db.refresh(diya)
    assert diya.blood_group == "O+"
    contact = db.query(nc_ContactDetails).filter(nc_ContactDetails.job_code == diya.job_code).one()
    assert contact.mobile_number == "9876543210"

    # Name and date of birth stay locked.
    with pytest.raises(HTTPException) as refused:
        update_employee_details(db, hr.user_id, {"job_code": str(diya.job_code), "changes": {"dob": "1990-01-01"}})
    assert refused.value.status_code == 403

    # An employee cannot use the HR path on someone else.
    other, _ = _employee(db, "Kabir", "Rao")
    with pytest.raises(HTTPException):
        update_employee_details(db, other.user_id, {"job_code": str(diya.job_code), "changes": {"bloodGroup": "B+"}})


def test_leave_balance_adjustment_up_and_down(db):
    hr = _login(db, security.HR_ADMIN)
    diya, _ = _employee(db)
    _credit(db, diya)  # January accrual
    before = get_balance(db, job_code=diya.job_code, type_code="EL", leave_year=YEAR).available_quantity

    # "change from 24 to 30" -> +6, worked out by the tool, not the model.
    tools = {t.name: t for t in hr_tools({"member_id": str(hr.user_id)}, db)}
    from services.ai import confirmation

    captured = {}
    confirmation_propose = confirmation.propose_confirmation

    def capture(**kwargs):
        captured.update(kwargs)

    import services.ai.hr.tools as hr_module

    hr_module.propose_confirmation = capture
    hr_module.require_conversation_id = lambda: uuid.uuid4()
    try:
        preview = json.loads(tools["propose_leave_balance_adjustment"].invoke({
            "job_code": str(diya.job_code), "employee_name": "Diya Patel",
            "from_value": "24", "to_value": "30", "leave_year": YEAR,
        }))
    finally:
        hr_module.propose_confirmation = confirmation_propose
    assert preview["preview"]["change"] == "+6"
    assert captured["arguments"]["quantity"] == "6"

    up = adjust_leave_balance(db, hr.user_id, captured["arguments"])
    assert up["hr_action"] == "leave_balance_adjusted"
    after_up = get_balance(db, job_code=diya.job_code, type_code="EL", leave_year=YEAR).available_quantity
    assert after_up == before + Decimal(6)

    # Re-using the first card after the balance moved is refused (H-10: stale card).
    with pytest.raises(HTTPException) as stale:
        adjust_leave_balance(db, hr.user_id, {**captured["arguments"], "quantity": "-3", "token": uuid.uuid4().hex})
    assert stale.value.status_code == 409 and "changed after the card was shown" in stale.value.detail

    # A fresh card carries the balance it showed.
    down = adjust_leave_balance(db, hr.user_id, {
        **captured["arguments"], "quantity": "-3", "token": uuid.uuid4().hex,
        "available_before": str(after_up),
    })
    assert down["details"]["change"] == "-3"
    after_down = get_balance(db, job_code=diya.job_code, type_code="EL", leave_year=YEAR).available_quantity
    assert after_down == after_up - Decimal(3)


# --- H-10: the balance-adjustment card comes from the database; Confirm re-checks it ---


def _propose_adjustment(db, hr, payload):
    """Run the proposal tool, capturing the confirmation it would store."""
    import services.ai.hr.tools as hr_module

    tools = {t.name: t for t in hr_tools({"member_id": str(hr.user_id)}, db)}
    captured = {}
    original = (hr_module.propose_confirmation, hr_module.require_conversation_id)
    hr_module.propose_confirmation = lambda **kwargs: captured.update(kwargs)
    hr_module.require_conversation_id = lambda: uuid.uuid4()
    try:
        result = json.loads(tools["propose_leave_balance_adjustment"].invoke(payload))
    finally:
        hr_module.propose_confirmation, hr_module.require_conversation_id = original
    return result, captured


def test_balance_adjustment_card_comes_from_the_database_and_confirm_rechecks_it(db):
    hr = _login(db, security.HR_ADMIN)
    diya, _ = _employee(db)
    _credit(db, diya)
    payload = {"job_code": str(diya.job_code), "change_by": "2", "leave_year": YEAR}

    # The model named someone else for this job code: refused, nothing proposed.
    refused, captured = _propose_adjustment(db, hr, {**payload, "employee_name": "Rahul Mehta"})
    assert refused["refused"] is True and "Diya Patel" in refused["error"] and not captured

    # A matching name (any case, first name only) is accepted; the card shows the database record.
    card, captured = _propose_adjustment(db, hr, {**payload, "employee_name": "diya"})
    assert card["preview"]["employee_name"] == "Diya Patel"
    assert card["preview"]["employee_code"] == diya.employee_code
    assert captured["arguments"]["employee_name"] == "Diya Patel"  # stored from the database, not the model
    arguments = captured["arguments"]

    # Renamed after the card was shown: Confirm refuses.
    diya.full_name = "Diya Shah"
    db.flush()
    with pytest.raises(HTTPException) as renamed:
        adjust_leave_balance(db, hr.user_id, arguments)
    assert renamed.value.status_code == 409
    diya.full_name = "Diya Patel"
    db.flush()

    # HR access is re-checked on Confirm.
    hr.accessLevel = security.EMPLOYEE
    db.flush()
    with pytest.raises(HTTPException) as demoted:
        adjust_leave_balance(db, hr.user_id, arguments)
    assert demoted.value.status_code == 403
    hr.accessLevel = security.HR_ADMIN
    db.flush()

    before = get_balance(db, job_code=diya.job_code, type_code="EL", leave_year=YEAR).available_quantity
    done = adjust_leave_balance(db, hr.user_id, arguments)
    assert done["summary"].startswith("Diya Patel: +2")
    assert get_balance(db, job_code=diya.job_code, type_code="EL", leave_year=YEAR).available_quantity == before + 2
