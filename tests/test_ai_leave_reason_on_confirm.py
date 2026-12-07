"""Leave requests confirmed from chat need a reason typed on the Confirm card."""

import pytest
from fastapi import HTTPException

from services.ai.confirmation import LEAVE_REASON_REQUIRED, _with_reason

DOCUMENT = {"type_code": "EL", "start_date": "2026-12-16", "end_date": "2026-12-17", "portion": "full", "reason": None}


@pytest.mark.parametrize("action", ["submit_leave_request", "submit_leave_for_report"])
def test_a_leave_request_without_a_reason_is_refused(action):
    with pytest.raises(HTTPException) as caught:
        _with_reason(action, DOCUMENT, "   ")
    assert caught.value.status_code == 422
    assert caught.value.detail == LEAVE_REASON_REQUIRED


def test_the_card_reason_is_used_and_tidied():
    assert _with_reason("submit_leave_request", DOCUMENT, "  family   function ")["reason"] == "family function"


def test_a_reason_given_in_chat_is_enough():
    stored = {**DOCUMENT, "reason": "doctor visit"}
    assert _with_reason("submit_leave_request", stored, None)["reason"] == "doctor visit"


def test_other_actions_are_untouched():
    document = {"leave_request_code": "x", "session_ids": [], "reason": "plans changed"}
    assert _with_reason("cancel_own_leave", document, None) is document
