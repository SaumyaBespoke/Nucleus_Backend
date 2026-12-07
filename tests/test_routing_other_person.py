"""Live QA #23: 'change her blood group' must not route to the own-profile tool."""

import pytest

from services.ai.routing_hints import (
    OTHER_PERSON_HINT,
    OTHER_PERSON_NOT_ALLOWED_HINT,
    about_another_person,
    self_service_routing_hint,
)


@pytest.mark.parametrize("message", [
    "change her blood group to O+",
    "change Diya's phone to 9876543210",
    "change Diya’s phone",
    "update the address for Rohan",
])
def test_requests_about_someone_else_get_the_hr_route(message):
    assert about_another_person(message)
    assert self_service_routing_hint(message, hr_editor=True) == OTHER_PERSON_HINT
    # An employee without HR tools is told plainly that only their own profile can change.
    assert self_service_routing_hint(message, hr_editor=False) == OTHER_PERSON_NOT_ALLOWED_HINT


@pytest.mark.parametrize("message", [
    "change my blood group to O+",
    "update my phone",
    "What's my blood group",
    "my blood group is B positive",
])
def test_own_requests_keep_the_self_service_route(message):
    assert not about_another_person(message)
    assert self_service_routing_hint(message).startswith("Self-service routing")


@pytest.mark.parametrize("message", [
    "who are working under me",
    "Who works under me?",
    "show my team",
    "list my direct reports",
    "who reports to me",
])
def test_team_questions_always_fetch_the_team(message):
    # QA #20 (live): a repeated team question was answered from memory and dropped a person.
    from services.ai.routing_hints import TEAM_HINT

    assert self_service_routing_hint(message) == TEAM_HINT


@pytest.mark.parametrize("message", ["show my team's leave balances", "is anyone in my team on leave tomorrow"])
def test_team_leave_questions_keep_their_own_route(message):
    from services.ai.routing_hints import TEAM_HINT

    assert self_service_routing_hint(message) != TEAM_HINT


@pytest.mark.parametrize("message", [
    "show leave balances of my team",
    "how many leaves are left for my direct reports",
    "Leave Balances for Direct Reports",
])
def test_team_balance_questions_get_one_table(message):
    # QA #26: the whole team's balances come back in one consistent table, fetched fresh.
    from services.ai.routing_hints import TEAM_BALANCE_HINT

    assert self_service_routing_hint(message) == TEAM_BALANCE_HINT


def test_own_balance_is_not_routed_to_the_team():
    from services.ai.routing_hints import TEAM_BALANCE_HINT

    assert self_service_routing_hint("what is my leave balance") != TEAM_BALANCE_HINT


def test_reading_a_colleagues_basic_details_goes_to_the_colleague_lookup():
    # QA #9: everyone may read a colleague's blood group, phone, email and emergency number.
    from services.ai.routing_hints import COLLEAGUE_HINT

    assert self_service_routing_hint("show the blood group of Diya Patel", hr_editor=False) == COLLEAGUE_HINT
