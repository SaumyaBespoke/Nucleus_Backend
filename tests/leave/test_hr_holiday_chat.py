"""Company holidays managed through the assistant (HR Admin only, behind a Confirm card).

Proposal tools run with the confirmation store captured (so nothing is written when a card is
shown); confirm handlers run the way the confirmation consumer calls them, inside the shared
rolled-back transaction on nucleus_alembic_scratch. Years 2087-2088 keep clear of real data.
"""

import json
import uuid
from datetime import date

import pytest
from fastapi import HTTPException

import security
import services.ai.hr.tools as hr_module
from models.leave_policy import nc_company_holiday
from models.user import nc_user
from schemas.ai.assistant import validate_confirmation_result
from services.ai.hr.mutations import (
    ADD_HOLIDAY,
    CORRECT_HOLIDAY,
    HR_HANDLERS,
    REMOVE_HOLIDAY,
    add_company_holiday,
    correct_company_holiday,
    remove_company_holiday,
)
from services.ai.hr.tools import hr_tools
from services.leave.policy_service import add_holiday, list_holidays
from tests.leave.test_reads import _CODES, db  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def holiday_table(db):
    nc_company_holiday.__table__.create(db.connection(), checkfirst=True)


def _login(db, access):
    row = nc_user(
        user_code=next(_CODES),
        firstName="Chat",
        lastName="Holiday",
        emailID=f"chat.holiday.{next(_CODES)}@example.test",
        accessLevel=access,
        status=1,
        deleted=False,
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def hr(db):
    return _login(db, security.HR_ADMIN)


def _holidays(db, year):
    return [(h.holiday_date.isoformat(), h.holiday_name) for h in list_holidays(db, year=year)]


def _propose(db, user, tool_name, payload):
    """Run a proposal tool and capture the confirmation it would store (no write happens)."""
    tools = {t.name: t for t in hr_tools({"member_id": str(user.user_id)}, db)}
    captured = {}
    original = (hr_module.propose_confirmation, hr_module.require_conversation_id)
    hr_module.propose_confirmation = lambda **kwargs: captured.update(kwargs)
    hr_module.require_conversation_id = lambda: uuid.uuid4()
    try:
        result = json.loads(tools[tool_name].invoke(payload))
    finally:
        hr_module.propose_confirmation, hr_module.require_conversation_id = original
    return result, captured


def _confirm(db, user, captured):
    """What the consumer does on Confirm: run the stored handler and validate its response."""
    result = HR_HANDLERS[captured["tool_name"]](db, user.user_id, captured["arguments"])
    return validate_confirmation_result(result)


# ---- authorization ------------------------------------------------------------------------


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.ORGANIZATION_ADMIN, security.RECRUITER, security.PAYROLL_ADMIN])
def test_only_hr_admin_gets_holiday_change_tools(db, level):
    names = {t.name for t in hr_tools({"member_id": str(_login(db, level).user_id)}, db)}
    assert not names & {"propose_add_holiday", "propose_correct_holiday", "propose_remove_holiday"}


def test_hr_admin_gets_all_three_holiday_tools(db, hr):
    names = {t.name for t in hr_tools({"member_id": str(hr.user_id)}, db)}
    assert {"propose_add_holiday", "propose_correct_holiday", "propose_remove_holiday"} <= names


def test_confirm_handlers_recheck_hr_admin_access(db, hr):
    row = add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 8, 15), holiday_name="Independence Day")
    employee = _login(db, security.EMPLOYEE)
    stored = {"holiday_id": str(row.holiday_id), "holiday_date": "2087-08-15", "holiday_name": "Independence Day"}
    attempts = [
        (add_company_holiday, {"holiday_date": "2087-11-08", "holiday_name": "Diwali"}),
        (correct_company_holiday, {**stored, "holiday_date": "2087-08-16", "reason": "x"}),
        (remove_company_holiday, stored),
    ]
    for handler, arguments in attempts:
        with pytest.raises(HTTPException) as refused:
            handler(db, employee.user_id, arguments)
        assert refused.value.status_code == 403
        assert refused.value.detail == "Only an HR Admin can change company holidays."
    # An HR Admin demoted after the card was shown is refused too.
    _, captured = _propose(db, hr, "propose_remove_holiday", {"holiday_date": "2087-08-15"})
    hr.accessLevel = security.EMPLOYEE
    db.flush()
    with pytest.raises(HTTPException) as demoted:
        _confirm(db, hr, captured)
    assert demoted.value.status_code == 403
    assert _holidays(db, 2087) == [("2087-08-15", "Independence Day")]


# ---- add -------------------------------------------------------------------------------------


def test_add_shows_a_card_and_writes_only_on_confirm(db, hr):
    card, captured = _propose(db, hr, "propose_add_holiday", {"holiday_date": "2087-11-08", "holiday_name": "Diwali"})
    assert card["confirmation_required"] is True
    assert card["preview"] == {"action": ADD_HOLIDAY, "holiday_name": "Diwali", "holiday_date": "2087-11-08", "day": "Saturday"}
    assert captured["tool_name"] == ADD_HOLIDAY
    assert _holidays(db, 2087) == []  # nothing written until Confirm

    done = _confirm(db, hr, captured)
    assert done["hr_action"] == "holiday_added"
    assert done["summary"] == "Diwali added on 2087-11-08"
    assert _holidays(db, 2087) == [("2087-11-08", "Diwali")]


def test_cancelling_a_card_changes_nothing(db, hr):
    """Cancel only discards the card in the browser; the stored proposal is never executed."""
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 8, 15), holiday_name="Independence Day")
    _propose(db, hr, "propose_add_holiday", {"holiday_date": "2087-11-08", "holiday_name": "Diwali"})
    _propose(db, hr, "propose_correct_holiday", {"current_holiday_name": "Independence", "new_holiday_date": "2087-08-16"})
    _propose(db, hr, "propose_remove_holiday", {"holiday_date": "2087-08-15"})
    assert _holidays(db, 2087) == [("2087-08-15", "Independence Day")]


def test_duplicate_dates_are_refused_on_the_card_and_again_on_confirm(db, hr):
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 8, 15), holiday_name="Independence Day")
    card, captured = _propose(db, hr, "propose_add_holiday", {"holiday_date": "2087-08-15", "holiday_name": "Again"})
    assert card == {"error": "Independence Day is already a holiday on 2087-08-15."} and not captured

    # A card shown before someone else (e.g. the Holidays page) used the date is refused at Confirm.
    _, captured = _propose(db, hr, "propose_add_holiday", {"holiday_date": "2087-11-08", "holiday_name": "Diwali"})
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 11, 8), holiday_name="Diwali (page)")
    with pytest.raises(HTTPException) as taken:
        _confirm(db, hr, captured)
    assert taken.value.status_code == 409
    assert taken.value.detail == "2087-11-08 is already a company holiday. Nothing was changed."


def test_invalid_or_missing_details_ask_for_clarification(db, hr):
    out_of_range, captured = _propose(db, hr, "propose_add_holiday", {"holiday_date": "2101-01-01", "holiday_name": "Far"})
    assert "between 2000 and 2100" in out_of_range["error"] and not captured
    blank, captured = _propose(db, hr, "propose_add_holiday", {"holiday_date": "2087-01-01", "holiday_name": "  "})
    assert blank["clarification_needed"] is True and not captured
    nothing, captured = _propose(db, hr, "propose_remove_holiday", {})
    assert nothing["clarification_needed"] is True and not captured
    # Invalid calendar dates never reach the tool body.
    tools = {t.name: t for t in hr_tools({"member_id": str(hr.user_id)}, db)}
    with pytest.raises(Exception):
        tools["propose_add_holiday"].invoke({"holiday_date": "2087-02-30", "holiday_name": "Nope"})


# ---- change ----------------------------------------------------------------------------------


def test_change_a_holiday_date_by_its_name(db, hr):
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 11, 8), holiday_name="Diwali")
    card, captured = _propose(
        db, hr, "propose_correct_holiday", {"current_holiday_name": "diwali", "new_holiday_date": "2087-11-09"}
    )
    assert card["preview"]["from"] == "Diwali on 2087-11-08 (Saturday)"
    assert card["preview"]["to"] == "Diwali on 2087-11-09 (Sunday)"
    assert captured["tool_name"] == CORRECT_HOLIDAY
    assert _holidays(db, 2087) == [("2087-11-08", "Diwali")]

    done = _confirm(db, hr, captured)
    assert done["hr_action"] == "holiday_corrected"
    assert _holidays(db, 2087) == [("2087-11-09", "Diwali")]


def test_change_asks_which_one_when_a_name_matches_several_years(db, hr):
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 11, 8), holiday_name="Diwali")
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2088, 10, 27), holiday_name="Diwali")
    card, captured = _propose(db, hr, "propose_correct_holiday", {"current_holiday_name": "Diwali", "new_holiday_date": "2087-11-09"})
    assert card["clarification_needed"] is True and "2087-11-08" in card["error"] and "2088-10-27" in card["error"]
    assert not captured
    by_date, captured = _propose(
        db, hr, "propose_correct_holiday", {"current_holiday_date": "2088-10-27", "new_holiday_name": "Deepavali"}
    )
    assert by_date["preview"]["to"].startswith("Deepavali on 2088-10-27") and captured


def test_change_refuses_a_taken_date_and_a_card_that_went_stale(db, hr):
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 11, 8), holiday_name="Diwali")
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 11, 9), holiday_name="Govardhan Puja")
    clash, captured = _propose(db, hr, "propose_correct_holiday", {"current_holiday_name": "Diwali", "new_holiday_date": "2087-11-09"})
    assert clash == {"error": "Govardhan Puja is already a holiday on 2087-11-09."} and not captured

    _, captured = _propose(db, hr, "propose_correct_holiday", {"current_holiday_name": "Diwali", "new_holiday_date": "2087-11-10"})
    # Changed on the Holidays page before Confirm: the card's record is no longer current.
    first = _confirm(db, hr, captured)
    assert first["hr_action"] == "holiday_corrected"
    with pytest.raises(HTTPException) as stale:
        _confirm(db, hr, captured)
    assert stale.value.status_code == 409 and "changed or deleted after this card" in stale.value.detail


def test_change_with_nothing_to_change_asks(db, hr):
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 11, 8), holiday_name="Diwali")
    same, captured = _propose(db, hr, "propose_correct_holiday", {"current_holiday_name": "Diwali"})
    assert same["clarification_needed"] is True and not captured


# ---- delete ----------------------------------------------------------------------------------


def test_delete_by_date_shows_the_stored_holiday_and_deletes_on_confirm(db, hr):
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 8, 15), holiday_name="Independence Day")
    card, captured = _propose(db, hr, "propose_remove_holiday", {"holiday_date": "2087-08-15"})
    assert card["preview"]["action"] == REMOVE_HOLIDAY
    assert (card["preview"]["holiday_name"], card["preview"]["holiday_date"], card["preview"]["day"]) == (
        "Independence Day", "2087-08-15", "Friday",
    )
    assert captured["arguments"]["holiday_name"] == "Independence Day"  # from the database, not the model
    assert _holidays(db, 2087) == [("2087-08-15", "Independence Day")]

    done = _confirm(db, hr, captured)
    assert done == {
        "hr_action": "holiday_removed",
        "summary": "Independence Day on 2087-08-15 deleted",
        "details": {"holiday_name": "Independence Day", "holiday_date": "2087-08-15"},
    }
    assert _holidays(db, 2087) == []
    row = db.query(nc_company_holiday).filter(nc_company_holiday.holiday_date == date(2087, 8, 15)).one()
    assert row.is_current is False and row.superseded_by == hr.user_id  # kept for audit


def test_delete_refuses_missing_mismatched_and_already_deleted_holidays(db, hr):
    missing, captured = _propose(db, hr, "propose_remove_holiday", {"holiday_date": "2087-08-15"})
    assert missing == {"error": "There is no company holiday on 2087-08-15. Nothing was prepared."} and not captured

    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 8, 15), holiday_name="Independence Day")
    wrong, captured = _propose(db, hr, "propose_remove_holiday", {"holiday_date": "2087-08-15", "holiday_name": "Diwali"})
    assert wrong["clarification_needed"] is True and "Independence Day" in wrong["error"] and not captured

    _, captured = _propose(db, hr, "propose_remove_holiday", {"holiday_name": "Independence"})
    _confirm(db, hr, captured)
    with pytest.raises(HTTPException) as again:
        _confirm(db, hr, captured)  # deleted in the meantime (page or another card)
    assert again.value.status_code == 409 and "Nothing was changed" in again.value.detail


def test_delete_refuses_stored_arguments_that_do_not_match_the_record(db, hr):
    row = add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 8, 15), holiday_name="Independence Day")
    forged = {"holiday_id": str(row.holiday_id), "holiday_date": "2087-08-15", "holiday_name": "Something Else"}
    with pytest.raises(HTTPException) as refused:
        remove_company_holiday(db, hr.user_id, forged)
    assert refused.value.status_code == 409


def test_chat_and_page_share_the_same_records(db, hr):
    """A holiday added in chat is what the Holidays page lists, and a page change is what chat sees."""
    _, captured = _propose(db, hr, "propose_add_holiday", {"holiday_date": "2087-11-08", "holiday_name": "Diwali"})
    _confirm(db, hr, captured)
    assert _holidays(db, 2087) == [("2087-11-08", "Diwali")]  # the page's list_holidays
    add_holiday(db, actor_user_id=hr.user_id, holiday_date=date(2087, 8, 15), holiday_name="Independence Day")
    card, _ = _propose(db, hr, "propose_remove_holiday", {"holiday_name": "Independence Day"})
    assert card["preview"]["holiday_date"] == "2087-08-15"
