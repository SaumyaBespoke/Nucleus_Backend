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
    "show the blood group of Diya Patel",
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
