"""Profile read tools must supply factual answers; assistant_profile stays narrow."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

from services.ai.employee.tools import assistant_profile, employee_tools
from services.ai.graph import SYSTEM_PROMPT


def test_assistant_profile_excludes_sensitive_and_section_fields():
    employee = SimpleNamespace(
        employee_code=42,
        full_name="Ada Lovelace",
        first_name="Ada",
        middle_name=None,
        last_name="Lovelace",
        gender="Female",
        blood_group="O+",
        marital_status="Single",
        dob="1815-12-10",
        pan="ABCDE1234F",
        aadhaar="999988887777",
    )
    profile = assistant_profile(employee, "ada@example.com")
    assert profile == {
        "employee_code": 42,
        "full_name": "Ada Lovelace",
        "first_name": "Ada",
        "middle_name": None,
        "last_name": "Lovelace",
        "work_email": "ada@example.com",
    }
    blob = json.dumps(profile)
    assert "blood" not in blob.lower()
    assert "pan" not in blob.lower()
    assert "aadhaar" not in blob.lower()
    assert "family" not in blob.lower()
    assert "nominee" not in blob.lower()
    assert "bank" not in blob.lower()


def test_system_prompt_requires_profile_read_tools():
    assert "read_own_contact" in SYSTEM_PROMPT
    assert "read_own_demographics" in SYSTEM_PROMPT
    assert "list_own_nominees" in SYSTEM_PROMPT
    assert "Answer only from tool results" in SYSTEM_PROMPT
    assert "do not guess" in SYSTEM_PROMPT.lower()


def test_employee_tools_register_profile_reads():
    class _User:
        accessLevel = 1
        deleted = False

    class _Db:
        user = _User()

    names = {tool.name for tool in employee_tools({"member_id": str(uuid.uuid4())}, _Db())}
    expected = {
        "read_own_contact",
        "read_own_demographics",
        "list_own_family",
        "list_own_emergency_contacts",
        "list_own_education",
        "list_own_previous_employment",
        "list_own_nominees",
        "view_employee_profile",
    }
    assert expected <= names


def test_read_own_demographics_uses_backend_service(monkeypatch):
    member_id = uuid.uuid4()
    called = {}

    def fake_demographics(db, current_user):
        called["member_id"] = current_user["member_id"]
        return {"gender": "Female", "blood_group": "A+", "marital_status": "Single"}

    monkeypatch.setattr(
        "services.ai.employee.section_reads.get_own_demographics",
        fake_demographics,
    )

    class _User:
        accessLevel = 1
        deleted = False

    class _Db:
        user = _User()

        def rollback(self):
            return None

    tools = {item.name: item for item in employee_tools({"member_id": str(member_id)}, _Db())}
    raw = tools["read_own_demographics"].invoke({})
    body = json.loads(raw)
    assert body["demographics"]["blood_group"] == "A+"
    assert called["member_id"] == str(member_id)


def test_read_own_contact_surfaces_unavailable(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.setattr(
        "services.ai.employee.section_reads.get_own_contact",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            HTTPException(status_code=404, detail="contact details do not exist")
        ),
    )

    class _User:
        accessLevel = 1
        deleted = False

    class _Db:
        user = _User()

        def rollback(self):
            return None

    tools = {item.name: item for item in employee_tools({"member_id": str(uuid.uuid4())}, _Db())}
    body = json.loads(tools["read_own_contact"].invoke({}))
    assert "error" in body
    assert body["error"]


def test_list_own_family_and_nominees_are_dedicated_tools(monkeypatch):
    monkeypatch.setattr(
        "services.ai.employee.section_reads.list_own_family",
        lambda db, current_user: [{"full_name": "Parent", "relation_type": "Father"}],
    )
    monkeypatch.setattr(
        "services.ai.employee.section_reads.list_own_nominees",
        lambda db, current_user: [{"scheme": "PF", "share_percent": 100}],
    )

    class _User:
        accessLevel = 1
        deleted = False

    class _Db:
        user = _User()

        def rollback(self):
            return None

    tools = {item.name: item for item in employee_tools({"member_id": str(uuid.uuid4())}, _Db())}
    family = json.loads(tools["list_own_family"].invoke({}))
    nominees = json.loads(tools["list_own_nominees"].invoke({}))
    assert family["count"] == 1
    assert nominees["count"] == 1
    # Broad profile tool must not embed these sections.
    profile = assistant_profile(
        SimpleNamespace(
            employee_code=1,
            full_name="Ada",
            first_name="Ada",
            middle_name=None,
            last_name="Lovelace",
        ),
        "ada@example.com",
    )
    assert "family" not in profile
    assert "nominees" not in profile
