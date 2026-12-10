"""Own-profile self-service vs managing another employee's record.

* HR Admin / Super Admin get NO extra rights on their own record (bank, government IDs, broad
  personal details, employment details, their own name-change decision).
* HR Admin / Super Admin still manage other employees through the authorized routes; Recruiter
  and Employee do not.
* The assistant explains both scenarios from one permission table.

Runs on nucleus_alembic_scratch through the shared rolled-back ``postgres_db`` (fixtures from
test_c01_profile_access).
"""

from datetime import date

import pytest

import security
from models.employee_name_change import nc_employee_name_change_request
from services.ai.employee.tools import employee_tools
from services.ai.routing_hints import self_service_routing_hint
from services.employee.profile_permissions import (
    APPROVAL,
    EDITABLE,
    HR_WORKFLOW,
    UNSUPPORTED,
    profile_edit_permissions,
)
from services.leave.policy_service import OWN_EMPLOYMENT, PolicyForbidden, set_employment_dates, set_joining_date
from tests.test_c01_profile_access import _auth, _person, client, db  # noqa: F401  (fixtures)

BANK = {"bankName": "Example Bank", "accountNumber": "001234567890", "ifsc": "HDFC0001234",
        "account_type": "savings", "account_holder_name": "Kabir Rao"}
AADHAAR = {"id_type": "AADHAAR", "id_number": "234567890123"}
OWN_RECORD = "cannot be changed by self-service"


@pytest.fixture(autouse=True)
def name_change_table(db):
    nc_employee_name_change_request.__table__.create(db.connection(), checkfirst=True)
    db.commit()


# ---- bank and government IDs ----------------------------------------------------------------


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.RECRUITER, security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_nobody_adds_their_own_bank_or_government_id_by_self_service(client, db, level):
    me, profile = _person(db, level)
    for params in ({}, {"employee_code": profile.employee_code}):  # own record, implicit or by code
        bank = client.post("/api/1.0/addBankDetails", params=params, json=BANK, headers=_auth(me))
        ident = client.post("/api/1.0/addIdentification", params=params, json=AADHAAR, headers=_auth(me))
        assert bank.status_code == 403 and ident.status_code == 403, (bank.text, ident.text)
        if not params or level in (security.HR_ADMIN, security.ORGANIZATION_ADMIN):
            # (an employee using employee_code is refused even earlier: "Access denied")
            assert OWN_RECORD in bank.json()["message"] and OWN_RECORD in ident.json()["message"]
    # Reading their own (masked) records is unchanged.
    assert client.get("/api/1.0/getBankDetails", headers=_auth(me)).status_code == 200


@pytest.mark.parametrize("level", [security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_hr_and_super_admin_manage_another_employees_bank_and_ids(client, db, level):
    editor, _ = _person(db, level, "Hema")
    _, target = _person(db, security.EMPLOYEE, "Diya")
    other = {"employee_code": target.employee_code}
    assert client.post("/api/1.0/addBankDetails", params=other, json=BANK, headers=_auth(editor)).status_code == 200
    assert client.post("/api/1.0/addIdentification", params=other, json=AADHAAR, headers=_auth(editor)).status_code == 200
    masked = client.get("/api/1.0/getBankDetails", params=other, headers=_auth(editor)).json()
    assert masked["bankDetails"][0]["accountNumber"] == "********7890"


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.RECRUITER])
def test_recruiters_and_employees_get_no_access_to_others_sensitive_records(client, db, level):
    actor, _ = _person(db, level, "Ravi")
    _, target = _person(db, security.EMPLOYEE, "Diya")
    other = {"employee_code": target.employee_code}
    assert client.post("/api/1.0/addBankDetails", params=other, json=BANK, headers=_auth(actor)).status_code == 403
    assert client.get("/api/1.0/getBankDetails", params=other, headers=_auth(actor)).status_code == 403
    assert client.put("/api/1.0/updatePersonalDetails", params=other, json={"fatherName": "X"},
                      headers=_auth(actor)).status_code == 403


# ---- broad personal details ----------------------------------------------------------------


@pytest.mark.parametrize("level", [security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_admins_update_others_personal_details_but_not_their_own(client, db, level):
    editor, own = _person(db, level, "Hema")
    _, target = _person(db, security.EMPLOYEE, "Diya")
    other = client.put("/api/1.0/updatePersonalDetails", params={"employee_code": target.employee_code},
                       json={"fatherName": "Ramesh Patel"}, headers=_auth(editor))
    assert other.status_code == 200, other.text
    for params in ({}, {"employee_code": own.employee_code}):
        mine = client.put("/api/1.0/updatePersonalDetails", params=params, json={"fatherName": "Self"},
                          headers=_auth(editor))
        assert mine.status_code == 403
    # Legal name, DOB and nationality stay blocked even on another employee.
    for blocked in ({"firstName": "New"}, {"dob": "1990-01-01"}, {"nationality": "India"}):
        assert client.put("/api/1.0/updatePersonalDetails", params={"employee_code": target.employee_code},
                          json=blocked, headers=_auth(editor)).status_code == 403


def test_hr_admin_keeps_normal_self_service(client, db):
    hr, _ = _person(db, security.HR_ADMIN, "Hema")
    response = client.put("/api/1.0/me/demographics", json={"bloodGroup": "O+"}, headers=_auth(hr))
    assert response.status_code == 200, response.text


# ---- legal name: request + approval by ANOTHER HR Admin --------------------------------------


def _request_name_change(client, login, first="Hemalatha"):
    response = client.post("/api/1.0/me/name-change-requests",
                           json={"firstName": first, "lastName": "Rao"}, headers=_auth(login))
    assert response.status_code == 200, response.text
    return response.json()["request"]["request_id"]


def test_hr_admin_cannot_decide_their_own_name_change(client, db):
    hr, _ = _person(db, security.HR_ADMIN, "Hema")
    colleague, _ = _person(db, security.HR_ADMIN, "Anita")
    request_id = _request_name_change(client, hr)
    for decision in ("approve", "reject"):
        own = client.post(f"/api/1.0/hr/name-change-requests/{request_id}/{decision}", json={}, headers=_auth(hr))
        assert own.status_code == 403
        assert own.json()["message"] == "Your own name-change request must be decided by another HR Admin."
    approved = client.post(f"/api/1.0/hr/name-change-requests/{request_id}/approve", json={}, headers=_auth(colleague))
    assert approved.status_code == 200, approved.text


def test_super_admin_and_others_cannot_decide_name_changes(client, db):
    _, _ = _person(db, security.HR_ADMIN, "Hema")
    employee, _ = _person(db, security.EMPLOYEE, "Diya")
    request_id = _request_name_change(client, employee, "Divya")
    for level in (security.ORGANIZATION_ADMIN, security.RECRUITER, security.EMPLOYEE):
        actor, _ = _person(db, level, "Other")
        assert client.post(f"/api/1.0/hr/name-change-requests/{request_id}/approve", json={},
                           headers=_auth(actor)).status_code == 403


# ---- employment details: another HR Admin --------------------------------------------------


def test_hr_admin_cannot_change_their_own_employment_details(db):
    hr, own = _person(db, security.HR_ADMIN, "Hema")
    colleague, _ = _person(db, security.HR_ADMIN, "Anita")
    with pytest.raises(PolicyForbidden) as joining:
        set_joining_date(db, actor_user_id=hr.user_id, job_code=own.job_code, date_of_joining=date(2020, 1, 1))
    assert str(joining.value) == OWN_EMPLOYMENT
    with pytest.raises(PolicyForbidden):
        set_employment_dates(db, actor_user_id=hr.user_id, job_code=own.job_code, reporting_manager_user_id=None)
    record = set_joining_date(db, actor_user_id=colleague.user_id, job_code=own.job_code, date_of_joining=date(2020, 1, 1))
    assert record.date_of_joining == date(2020, 1, 1)


def test_employment_card_is_refused_for_ones_own_record(db):
    import json
    import uuid

    import services.ai.employee.tools as module

    hr, own = _person(db, security.HR_ADMIN, "Hema")
    tools = {t.name: t for t in employee_tools({"member_id": str(hr.user_id)}, db)}
    del module, uuid
    result = json.loads(tools["propose_joining_date"].invoke({"job_code": str(own.job_code), "date_of_joining": "2020-01-01"}))
    assert result["refused"] is True and OWN_EMPLOYMENT in result["error"]


# ---- the assistant's permission table -------------------------------------------------------


def _table(db, level, scope):
    login, _ = _person(db, level, "Asker")
    return profile_edit_permissions(db, login.user_id, scope)


SELF_SERVICE_FIELDS = [
    "Contact details (phone, alternate number, personal email, addresses)",
    "Personal details (gender, blood group, marital status, spouse name, marriage date)",
    "Emergency contacts", "Family members", "Education", "Previous employment", "Nominees",
    "Profile photo", "Legal name (first, middle, last)",
]
HR_ONLY_WORDING = ("HR Admin", "Super Admin", "Updated by", "HR records", "employment workflow", "employee code")


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_own_profile_answer_is_self_service_only_and_identical_for_every_role(db, level):
    """Reported: an employee asking "Which fields can I edit?" got HR Admin editing steps."""
    own = _table(db, level, "own")
    assert own == _table(db, security.EMPLOYEE, "own")
    assert [row["field"] for row in own["fields"]] == SELF_SERVICE_FIELDS
    assert {row["category"] for row in own["fields"]} == {EDITABLE, APPROVAL}
    for wording in HR_ONLY_WORDING:
        assert wording not in own["answer"], wording
    for field in SELF_SERVICE_FIELDS:
        assert field in own["answer"]
    assert "your name changes after HR approves it" in own["answer"]
    named = own["answer"].split("not editable through self-service:")[1]
    for item in ("date of birth", "nationality", "bank details", "government and statutory IDs", "employment details"):
        assert item in named


def test_recruiter_own_answer_adds_only_their_recruitment_line(db):
    recruiter = _table(db, security.RECRUITER, "own")
    employee = _table(db, security.EMPLOYEE, "own")
    assert recruiter["fields"] == employee["fields"]
    assert recruiter["answer"].startswith(employee["answer"])
    assert recruiter["answer"].endswith("It does not give access to other employees' profiles.")


def test_own_and_other_tables_come_from_the_same_definitions():
    from services.employee import profile_permissions as pp

    own_rows = {row[0]: row[1] for row in pp._OWN}
    assert own_rows["Bank details"] == HR_WORKFLOW and own_rows["Date of birth"] == UNSUPPORTED
    assert [row[0] for row in pp._OWN if row[1] in pp.SELF_SERVICE] == SELF_SERVICE_FIELDS


# ---- the reply for an own-profile question is the prepared answer, word for word ------------


def _turn(scope, model_reply, extra_call=False):
    import json

    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

    from services.employee.profile_permissions import _own_answer, _rows, _OTHER

    payload = _own_answer(False) if scope == "own" else {"fields": _rows(_OTHER), "allowed": True}
    calls = [{"name": "read_profile_edit_permissions", "args": {"scope": scope}, "id": "c1"}]
    if extra_call:
        calls.append({"name": "list_leave_balances", "args": {}, "id": "c2"})
    messages = [
        SystemMessage(content="system"),
        HumanMessage(content="Which fields can I edit?"),
        AIMessage(content="", tool_calls=calls),
        ToolMessage(content=json.dumps(payload), tool_call_id="c1"),
    ]
    if extra_call:
        messages.append(ToolMessage(content="[]", tool_call_id="c2"))
    messages.append(AIMessage(content=model_reply))
    return messages, payload


def test_own_profile_reply_is_the_prepared_answer_even_if_the_model_expands_it():
    from services.ai.graph import final_text

    messages, payload = _turn("own", "| Bank details | Updated by an HR Admin or Super Admin |")
    reply = final_text(messages)
    assert reply == payload["answer"]
    assert "HR Admin" not in reply


def test_other_employee_and_mixed_questions_keep_the_model_reply():
    from services.ai.graph import final_text

    other, _ = _turn("other", "HR table answer")
    assert final_text(other) == "HR table answer"
    mixed, _ = _turn("own", "Fields and your leave balance", extra_call=True)
    assert final_text(mixed) == "Fields and your leave balance"


@pytest.mark.parametrize("level", [security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_admins_get_the_other_employee_table(db, level):
    table = _table(db, level, "other")
    assert table["allowed"] is True
    by_field = {row["field"]: row["category"] for row in table["fields"]}
    # Supported by the HR records API even without a chat action: not "impossible".
    assert by_field["Emergency contacts, family members, education, previous employment, nominees"] == HR_WORKFLOW
    assert by_field["Bank details and government IDs"] == HR_WORKFLOW
    assert by_field["Legal name"] == APPROVAL
    assert by_field["Date of birth, nationality"] == UNSUPPORTED


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.RECRUITER])
def test_others_are_told_only_hr_manages_other_records(db, level):
    table = _table(db, level, "other")
    assert table["allowed"] is False and "fields" not in table


def test_permission_tool_is_bound_and_contains_no_employee_data(db):
    import json

    login, _ = _person(db, security.HR_ADMIN, "Hema")
    tools = {t.name: t for t in employee_tools({"member_id": str(login.user_id)}, db)}
    own = json.loads(tools["read_profile_edit_permissions"].invoke({"scope": "own"}))
    assert own["fields"] and "Hema" not in json.dumps(own) and str(login.user_id) not in json.dumps(own)


@pytest.mark.parametrize(
    "question,scope",
    [
        ("Which fields can I edit in my own profile?", "own"),
        ("Which fields can I edit?", "own"),
        ("What can I update in my profile?", "own"),
        ("Can I change my personal details?", "own"),
        ("What information can I modify myself?", "own"),
        ("What details can I change in my profile?", "own"),
        ("Which fields can I edit for another employee?", "other"),
        ("What can HR Admin change in an employee's profile?", "other"),
        ("Which fields of Diya's record can I update?", "other"),
    ],
)
def test_permission_questions_route_to_the_table(question, scope):
    hint = self_service_routing_hint(question)
    assert hint and f"scope='{scope}'" in hint
