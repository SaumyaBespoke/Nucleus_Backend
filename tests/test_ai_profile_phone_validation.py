"""Regression: phone validation on HTTP schema, AI propose, and confirm consume."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from schemas.self_service import SelfServiceContactUpdate
from services.ai.confirmation import bind_conversation, clear_confirmation_context
from services.ai.employee.self_service_mutations import UPDATE_OWN_CONTACT, update_own_contact_confirmed
from services.ai.employee.tools import OwnContactUpdateArguments, employee_tools
from services.employee.ai_payload_validation import validated_contact_payload
from services.employee.self_service import update_own_contact


VALID_PHONES = ("+919876543210", "9876543210", "+91 98765 43210")
INVALID_PHONES = (
    "",
    "   ",
    "123",
    "abcdefghij",
    "98765",
    "+449876543210",
    "1234567890",
    "+91-abc-def",
    "0000000000",
)


@pytest.mark.parametrize("phone", VALID_PHONES)
def test_schema_accepts_supported_phone_formats(phone):
    model = SelfServiceContactUpdate.model_validate({"mobile_number": phone})
    assert model.mobile_number is not None
    # Whitespace may be stripped; digits must still match the submitted number.
    compact = phone.strip().replace(" ", "")
    assert model.mobile_number == compact


@pytest.mark.parametrize("phone", INVALID_PHONES)
def test_schema_rejects_invalid_empty_malformed_phones(phone):
    with pytest.raises(ValidationError):
        SelfServiceContactUpdate.model_validate({"mobile_number": phone})


@pytest.mark.parametrize("phone", INVALID_PHONES)
def test_validated_contact_payload_rejects_invalid_phones(phone):
    with pytest.raises(HTTPException) as exc:
        validated_contact_payload({"mobile_number": phone})
    assert exc.value.status_code == 422
    assert "mobile" in str(exc.value.detail).lower() or "phone" in str(exc.value.detail).lower() or "indian" in str(
        exc.value.detail
    ).lower()


@pytest.mark.parametrize("phone", INVALID_PHONES)
def test_update_own_contact_rejects_invalid_before_db(phone, monkeypatch):
    called = {"resolve": False}

    def boom(*_args, **_kwargs):
        called["resolve"] = True
        raise AssertionError("DB must not be touched for invalid phones")

    monkeypatch.setattr("services.employee.self_service.resolve_employee", boom)
    with pytest.raises(HTTPException) as exc:
        update_own_contact(
            object(),
            current_user={"member_id": str(uuid.uuid4())},
            payload={"mobile_number": phone},
        )
    assert exc.value.status_code == 422
    assert called["resolve"] is False


@pytest.mark.parametrize("phone", INVALID_PHONES)
def test_own_contact_tool_args_reject_invalid_phones(phone):
    with pytest.raises(ValidationError):
        OwnContactUpdateArguments.model_validate({"mobile_number": phone})


@pytest.mark.parametrize("phone", INVALID_PHONES)
def test_ai_propose_rejects_invalid_phone_without_confirmation_token(phone, monkeypatch):
    proposed = {"called": False}

    def fail_propose(**_kwargs):
        proposed["called"] = True
        raise AssertionError("confirmation token must not be created for invalid phones")

    monkeypatch.setattr("services.ai.employee.tools.propose_confirmation", fail_propose)

    class _User:
        accessLevel = 1
        deleted = False

    class _Db:
        user = _User()

        def rollback(self):
            return None

    tools = {item.name: item for item in employee_tools({"member_id": str(uuid.uuid4())}, _Db())}
    tool = tools["propose_update_own_contact"]
    conversation_id = uuid.uuid4()
    bind_conversation(conversation_id)
    try:
        # LangChain may reject at args_schema; either path must refuse without a token.
        try:
            raw = tool.invoke({"mobile_number": phone})
        except ValidationError:
            assert proposed["called"] is False
            return
        body = json.loads(raw) if isinstance(raw, str) else raw
        assert body.get("validation_failed") is True or "error" in body
        assert "confirmation_required" not in body
        assert proposed["called"] is False
    finally:
        clear_confirmation_context()


def test_ai_propose_accepts_valid_phone_and_creates_confirmation(monkeypatch):
    captured = {}

    def capture_propose(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("services.ai.employee.tools.propose_confirmation", capture_propose)

    class _User:
        accessLevel = 1
        deleted = False

    class _Db:
        user = _User()

        def rollback(self):
            return None

    tools = {item.name: item for item in employee_tools({"member_id": str(uuid.uuid4())}, _Db())}
    bind_conversation(uuid.uuid4())
    try:
        raw = tools["propose_update_own_contact"].invoke({"mobile_number": "+919876543210"})
        body = json.loads(raw)
        assert body["confirmation_required"] is True
        assert body["preview"]["mobile_number"] == "+919876543210"
        assert captured["tool_name"] == UPDATE_OWN_CONTACT
        assert captured["arguments"]["mobile_number"] == "+919876543210"
    finally:
        clear_confirmation_context()


def test_confirm_consume_revalidates_invalid_phone(monkeypatch):
    """Tampered/stale confirmation arguments must not persist."""
    monkeypatch.setattr(
        "services.ai.employee.self_service_mutations.security.get_request_user",
        lambda *_args, **_kwargs: SimpleNamespace(accessLevel=1, deleted=False),
    )
    resolved = {"called": False}

    def boom_resolve(*_args, **_kwargs):
        resolved["called"] = True
        raise AssertionError("invalid phone must not reach employee resolution")

    monkeypatch.setattr("services.employee.self_service.resolve_employee", boom_resolve)
    with pytest.raises(HTTPException) as exc:
        update_own_contact_confirmed(
            object(),
            uuid.uuid4(),
            {"mobile_number": "not-a-phone"},
        )
    assert exc.value.status_code == 422
    assert resolved["called"] is False
