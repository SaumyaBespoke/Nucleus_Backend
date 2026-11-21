"""Regression tests for AI self-service routing, normalization, and tool binding."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from schemas.lookups import canonical_blood_group, canonical_gender, canonical_marital_status
from schemas.self_service import SelfServiceDemographicsUpdate
from services.ai.graph import SYSTEM_PROMPT, conversation_messages
from services.ai.routing_hints import self_service_routing_hint
from services.employee.ai_payload_validation import validated_demographics_payload


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("B+", "B+"),
        ("b+", "B+"),
        ("B positive", "B+"),
        ("b pos", "B+"),
        ("O-", "O-"),
        ("o negative", "O-"),
        ("AB+", "AB+"),
        ("ab positive", "AB+"),
        ("A-", "A-"),
    ],
)
def test_canonical_blood_group_aliases(raw, expected):
    assert canonical_blood_group(raw) == expected


@pytest.mark.parametrize("raw", ["X+", "banana", "positive", ""])
def test_canonical_blood_group_rejects_invalid(raw):
    with pytest.raises(ValueError):
        canonical_blood_group(raw)


def test_demographics_schema_accepts_spoken_blood_group():
    model = SelfServiceDemographicsUpdate.model_validate({"bloodGroup": "B positive"})
    assert model.bloodGroup == "B+"
    cleaned = validated_demographics_payload({"bloodGroup": "b pos"})
    assert cleaned["bloodGroup"] == "B+"


def test_demographics_schema_normalizes_gender_and_marital():
    model = SelfServiceDemographicsUpdate.model_validate(
        {"gender": "female", "maritalStatus": "married"}
    )
    assert model.gender == "Female"
    assert model.maritalStatus == "Married"
    assert canonical_gender("Male") == "Male"
    assert canonical_marital_status("Single") == "Single"


def test_routing_hint_for_blood_group_forces_demographics_tool():
    hint = self_service_routing_hint("Change my blood group to B+.")
    assert hint is not None
    assert "propose_update_own_demographics" in hint
    assert "cannot be updated from chat" in hint


def test_routing_hint_for_contact_and_verification():
    contact = self_service_routing_hint("Update my phone number please")
    assert contact is not None
    assert "propose_update_own_contact" in contact
    verify = self_service_routing_hint("Did you save my new phone number?")
    assert verify is not None
    assert "read_own_contact" in verify
    assert "cannot verify" in verify


def test_routing_hint_absent_for_unrelated_message():
    assert self_service_routing_hint("What is the EL accrual policy?") is None


def test_conversation_messages_injects_routing_hint():
    messages = conversation_messages("Change my blood group to B+.", history=[])
    assert isinstance(messages[0], SystemMessage)
    assert any(
        isinstance(item, SystemMessage)
        and "propose_update_own_demographics" in str(item.content)
        for item in messages
    )
    assert isinstance(messages[-1], HumanMessage)
    assert "blood group" in messages[-1].content.lower()


def test_system_prompt_forbids_false_self_service_refusals():
    lowered = SYSTEM_PROMPT.lower()
    assert "propose_update_own_demographics" in lowered
    assert "blood group" in lowered
    assert "never reply that these cannot be updated from chat" in lowered
    assert "never say you cannot verify from chat" in lowered
    assert "date of birth" in lowered
    assert "nationality" in lowered


def test_employee_tools_include_all_self_service_propose_tools(monkeypatch):
    import security
    import services.ai.employee.tools as employee_tools_module

    class _User:
        accessLevel = security.EMPLOYEE
        deleted = False
        user_id = uuid.uuid4()
        status = True

    monkeypatch.setattr(security, "get_request_user", lambda current_user, db: _User())
    monkeypatch.setattr(employee_tools_module, "_hr_updates_allowed", lambda current_user, db: False)
    tools = employee_tools_module.employee_tools(
        {"member_id": str(uuid.uuid4())},
        MagicMock(),
    )
    names = {tool.name for tool in tools}
    required = {
        "propose_update_own_contact",
        "propose_update_own_demographics",
        "propose_name_change_request",
        "propose_add_own_family",
        "propose_update_own_family",
        "propose_delete_own_family",
        "propose_add_own_emergency_contact",
        "propose_update_own_emergency_contact",
        "propose_delete_own_emergency_contact",
        "propose_add_own_education",
        "propose_update_own_education",
        "propose_delete_own_education",
        "propose_add_own_previous_employment",
        "propose_update_own_previous_employment",
        "propose_delete_own_previous_employment",
        "propose_add_own_nominee",
        "propose_update_own_nominee",
        "propose_delete_own_nominee",
        "read_own_contact",
        "read_own_demographics",
        "list_own_family",
        "list_own_emergency_contacts",
        "list_own_education",
        "list_own_previous_employment",
        "list_own_nominees",
    }
    missing = required - names
    assert missing == set()


def test_invalid_demographics_payload_raises_422():
    with pytest.raises(Exception) as caught:
        validated_demographics_payload({"bloodGroup": "not-a-group"})
    # HTTPException 422 from validation helper
    assert getattr(caught.value, "status_code", None) == 422
