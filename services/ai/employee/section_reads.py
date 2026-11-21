"""Read-only tools for employee-maintained profile sections.

Family and nominee details are returned only by dedicated tools so they are not
bundled into broad profile summaries.
"""

from __future__ import annotations

from uuid import UUID

from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict

from services.ai.errors import tool_result
from services.employee.profile_sections import (
    list_own_education,
    list_own_emergency_contacts,
    list_own_family,
    list_own_nominees,
    list_own_previous_employment,
)
from services.employee.self_service import get_own_contact, get_own_demographics


class EmptyArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


CONTACT_UNAVAILABLE = "Your contact details could not be read."
DEMOGRAPHICS_UNAVAILABLE = "Your demographics could not be read."
FAMILY_UNAVAILABLE = "Your family details could not be read."
EMERGENCY_UNAVAILABLE = "Your emergency contacts could not be read."
EDUCATION_UNAVAILABLE = "Your education records could not be read."
EXPERIENCE_UNAVAILABLE = "Your previous employment records could not be read."
NOMINEE_UNAVAILABLE = "Your nominee records could not be read."


def section_read_tools(current_user: dict, db) -> list:
    """Own-record profile reads. Identity always comes from the signed-in user."""

    @tool("read_own_contact", args_schema=EmptyArguments)
    def read_own_contact() -> str:
        """Read the signed-in user's phone, personal email, and address."""

        def _read():
            return {"contact": get_own_contact(db, current_user=current_user)}

        return tool_result(db, _read, CONTACT_UNAVAILABLE)

    @tool("read_own_demographics", args_schema=EmptyArguments)
    def read_own_demographics() -> str:
        """Read the signed-in user's gender, blood group, and marital status."""

        def _read():
            return {"demographics": get_own_demographics(db, current_user=current_user)}

        return tool_result(db, _read, DEMOGRAPHICS_UNAVAILABLE)

    @tool("list_own_family", args_schema=EmptyArguments)
    def list_own_family_tool() -> str:
        """List family members on the signed-in user's profile. Use only when family details are requested."""

        def _read():
            rows = list_own_family(db, current_user=current_user)
            return {"family": rows, "count": len(rows)}

        return tool_result(db, _read, FAMILY_UNAVAILABLE)

    @tool("list_own_emergency_contacts", args_schema=EmptyArguments)
    def list_own_emergency_contacts_tool() -> str:
        """List emergency contacts for the signed-in user."""

        def _read():
            rows = list_own_emergency_contacts(db, current_user=current_user)
            return {"emergency_contacts": rows, "count": len(rows)}

        return tool_result(db, _read, EMERGENCY_UNAVAILABLE)

    @tool("list_own_education", args_schema=EmptyArguments)
    def list_own_education_tool() -> str:
        """List education records for the signed-in user. Records are never HR-verified."""

        def _read():
            rows = list_own_education(db, current_user=current_user)
            return {"education": rows, "count": len(rows)}

        return tool_result(db, _read, EDUCATION_UNAVAILABLE)

    @tool("list_own_previous_employment", args_schema=EmptyArguments)
    def list_own_previous_employment_tool() -> str:
        """List previous employment for the signed-in user. Records are never HR-verified."""

        def _read():
            rows = list_own_previous_employment(db, current_user=current_user)
            return {"previous_employment": rows, "count": len(rows)}

        return tool_result(db, _read, EXPERIENCE_UNAVAILABLE)

    @tool("list_own_nominees", args_schema=EmptyArguments)
    def list_own_nominees_tool() -> str:
        """List nominee records for the signed-in user. Use only when nominees are explicitly requested."""

        def _read():
            rows = list_own_nominees(db, current_user=current_user)
            return {"nominees": rows, "count": len(rows)}

        return tool_result(db, _read, NOMINEE_UNAVAILABLE)

    # member_id kept for parity with other tool groups; ownership is always current_user.
    _ = UUID(str(current_user["member_id"]))
    return [
        read_own_contact,
        read_own_demographics,
        list_own_family_tool,
        list_own_emergency_contacts_tool,
        list_own_education_tool,
        list_own_previous_employment_tool,
        list_own_nominees_tool,
    ]
