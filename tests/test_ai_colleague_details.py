"""Every employee may read a colleague's five basic details from chat (QA #9)."""

from services.ai.org.tools import COLLEAGUE_FIELDS, match_colleagues
from services.ai.routing_hints import COLLEAGUE_HINT, self_service_routing_hint

PEOPLE = [
    {"name": "Diya Patel", "email": "diya@x", "phone": "1", "blood_group": "A+", "emergency_contact_number": "2", "role": "Employee"},
    {"name": "Divya Rao", "email": "divya@x", "phone": "3", "blood_group": None, "emergency_contact_number": None, "role": "Manager"},
    {"name": "Rohan Das", "email": "rohan@x", "phone": "4", "blood_group": "O+", "emergency_contact_number": "5", "role": "Employee"},
]


def test_only_the_five_agreed_fields_are_exposed():
    assert COLLEAGUE_FIELDS == ("name", "email", "phone", "blood_group", "emergency_contact_number")


def test_names_match_by_full_first_or_possessive_name():
    assert [p["name"] for p in match_colleagues(PEOPLE, "Diya Patel")] == ["Diya Patel"]
    assert [p["name"] for p in match_colleagues(PEOPLE, "rohan's")] == ["Rohan Das"]
    assert [p["name"] for p in match_colleagues(PEOPLE, "Di")] == ["Diya Patel", "Divya Rao"]
    assert match_colleagues(PEOPLE, "Nobody") == []


def test_lookups_route_to_the_colleague_tool_but_changes_do_not():
    assert self_service_routing_hint("What is Diya Patel's phone number and blood group?") == COLLEAGUE_HINT
    assert self_service_routing_hint("What is Sneha's emergency contact number?") == COLLEAGUE_HINT
    assert self_service_routing_hint("Change Diya's phone number to 9999999999") != COLLEAGUE_HINT


def test_own_photo_requests_always_get_the_upload_button():
    from services.ai.employee.photo_action import wants_photo_upload

    for message in ("Change my profile photo", "I want to update my profile photo", "Can I change my DP?"):
        assert wants_photo_upload(message)
    for message in ("Show Diya's photo", "Change her picture", "Update my phone number"):
        assert not wants_photo_upload(message)
