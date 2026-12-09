"""Assistant tools for Earned Leave encashment (HR policy effective 1 September 2026).

Reads are role-bound and use backend records; marking encashment is HR Admin only, goes
through a database-backed Confirm card, and is re-checked when Confirm is pressed.
"""

import json
import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

import security
from services.ai.graph import SYSTEM_PROMPT
from services.ai.hr.mutations import HR_HANDLERS, MARK_ENCASHED, mark_leave_encashed
from services.ai.hr.tools import hr_tools
from services.ai.leave.tools import leave_tools
from services.leave.el_position import el_position
from tests.leave.test_el_policy_2026 import (  # noqa: F401  (fixtures)
    _employee,
    _opening,
    _use,
    _user,
    db,
    policy2026,
)

D = Decimal
ENCASHMENT_TOOLS = {"read_my_leave_encashment", "list_pending_leave_encashments",
                    "read_employee_leave_encashment", "propose_leave_encashment"}


def _tools(user, db):
    current = {"member_id": str(user.user_id)}
    return {t.name: t for t in [*leave_tools(current, db), *hr_tools(current, db)]}


def _setup(db):
    hr = _user(db, security.HR_ADMIN, "Hema")
    employee, login, manager = _employee(db)
    _opening(db, hr, employee, "65")
    return hr, employee, login, manager


def _propose(db, hr, payload):
    import services.ai.hr.tools as hr_module

    tools = _tools(hr, db)
    captured = {}
    original = (hr_module.propose_confirmation, hr_module.require_conversation_id)
    hr_module.propose_confirmation = lambda **kwargs: captured.update(kwargs)
    hr_module.require_conversation_id = lambda: uuid.uuid4()
    try:
        result = json.loads(tools["propose_leave_encashment"].invoke(payload))
    finally:
        hr_module.propose_confirmation, hr_module.require_conversation_id = original
    return result, captured


def test_tools_are_bound_by_role(db, policy2026):
    hr, employee, login, _ = _setup(db)
    recruiter = _user(db, security.RECRUITER, "Rita")
    super_admin = _user(db, security.ORGANIZATION_ADMIN, "Anu")
    assert ENCASHMENT_TOOLS <= set(_tools(hr, db))
    for user in (login, recruiter, super_admin):
        names = set(_tools(user, db))
        assert "read_my_leave_encashment" in names
        assert not (ENCASHMENT_TOOLS - {"read_my_leave_encashment"}) & names
    # The own-data tool takes no arguments: an employee cannot name someone else.
    assert _tools(login, db)["read_my_leave_encashment"].args == {}


def test_employee_reads_own_position_pending_and_rules(db, policy2026):
    hr, employee, login, manager = _setup(db)
    other, _, _ = _employee(db)
    _opening(db, hr, other, "70")
    mine = json.loads(_tools(login, db)["read_my_leave_encashment"].invoke({}))
    assert (mine["el_position"], mine["maximum_balance"], mine["pending_encashment"]) == ("65", "60", "5")
    assert mine["policy"]["maximum_balance_days"] == "60"
    assert "does not calculate or make payments" in mine["policy"]["nucleus_role"]
    assert str(other.employee_code) not in json.dumps(mine)
    _use(db, employee, login, manager, date(2026, 11, 2), date(2026, 11, 4))
    after = json.loads(_tools(login, db)["read_my_leave_encashment"].invoke({}))
    assert after["pending_encashment"] == "2"                          # current backend record


def test_hr_reads_list_and_one_employee(db, policy2026):
    hr, employee, _, _ = _setup(db)
    listed = json.loads(_tools(hr, db)["list_pending_leave_encashments"].invoke({}))
    row = next(r for r in listed["rows"] if r["employee_code"] == employee.employee_code)
    assert (row["employee_name"], row["pending_encashment"]) == ("Asha Rao", "5")
    one = json.loads(_tools(hr, db)["read_employee_leave_encashment"].invoke({"job_code": str(employee.job_code)}))
    assert one["pending_encashment"] == "5" and one["encashment_history"] == []


def test_card_comes_from_the_database_and_nothing_changes_before_confirm(db, policy2026):
    hr, employee, _, _ = _setup(db)
    refused, captured = _propose(db, hr, {"job_code": str(employee.job_code), "employee_name": "Someone Else"})
    assert refused.get("refused") is True and captured == {}
    result, captured = _propose(db, hr, {"job_code": str(employee.job_code), "employee_name": "asha rao"})
    preview = result["preview"]
    assert result["confirmation_required"] is True
    assert (preview["employee_name"], preview["employee_code"]) == ("Asha Rao", employee.employee_code)
    assert (preview["pending_encashment_now"], preview["mark_as_encashed"], preview["pending_after"]) == (
        "5.0000", "5.0000", "0.0000")
    assert "does not calculate or make any payment" in preview["note"]
    assert captured["tool_name"] == MARK_ENCASHED and captured["arguments"]["expected_pending"] == "5.0000"
    # Proposing (asking in chat) changes nothing.
    assert el_position(db, employee.job_code).pending_encashment == D("5.0000")

    outcome = HR_HANDLERS[MARK_ENCASHED](db, hr.user_id, captured["arguments"])   # the Confirm click
    assert outcome["hr_action"] == "leave_encashment_marked"
    assert outcome["details"]["pending_after"] == "0.0000"
    assert "outside Nucleus" in outcome["summary"]
    assert el_position(db, employee.job_code).pending_encashment == D("0.0000")


def test_confirm_rechecks_stale_pending_and_authority(db, policy2026):
    hr, employee, login, manager = _setup(db)
    _, captured = _propose(db, hr, {"job_code": str(employee.job_code), "employee_name": "Asha Rao",
                                    "quantity": "5"})
    _use(db, employee, login, manager, date(2026, 11, 2), date(2026, 11, 4))   # after the card
    with pytest.raises(HTTPException) as stale:
        mark_leave_encashed(db, hr.user_id, captured["arguments"])
    assert stale.value.status_code == 409
    _, fresh = _propose(db, hr, {"job_code": str(employee.job_code), "employee_name": "Asha Rao"})
    hr.accessLevel = security.EMPLOYEE                                   # demoted before Confirm
    db.flush()
    with pytest.raises(HTTPException) as denied:
        mark_leave_encashed(db, hr.user_id, fresh["arguments"])
    assert denied.value.status_code == 403
    assert el_position(db, employee.job_code).pending_encashment == D("2.0000")


def test_partial_quantity_and_over_request(db, policy2026):
    hr, employee, _, _ = _setup(db)
    too_many, captured = _propose(db, hr, {"job_code": str(employee.job_code), "employee_name": "Asha Rao",
                                           "quantity": "6"})
    assert "only 5" in too_many["error"] and captured == {}
    _, captured = _propose(db, hr, {"job_code": str(employee.job_code), "employee_name": "Asha Rao",
                                    "quantity": "2"})
    mark_leave_encashed(db, hr.user_id, captured["arguments"])
    assert el_position(db, employee.job_code).pending_encashment == D("3.0000")


def test_no_tool_marks_encashment_directly_and_the_prompt_says_so():
    # Only a propose_* tool exists for this write; the handler runs only from a Confirm click.
    assert MARK_ENCASHED in HR_HANDLERS
    assert "propose_leave_encashment and the Confirm button" in SYSTEM_PROMPT
    assert "never say Nucleus has paid" in SYSTEM_PROMPT
