"""Employee Details tools.

Profile ownership stays in the existing personal-information service.
The assistant receives a reduced profile. The Employee Details API response
is unchanged. HR employment updates prepare a confirmation and do not write
during the proposal.
"""

from datetime import date
from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

import security
from models.employeeDetails import nc_EmployeeDetails
from models.jobDetails import nc_job_role
from schemas.lookups import validate_alternate_phone, validate_postal, validate_primary_phone
from services.ai.confirmation import propose_confirmation, require_conversation_id
from services.ai.employee.mutations import (
    SET_JOINING_DATE,
    SET_LAST_WORKING_DATE,
    SET_REPORTING_MANAGER,
)
from services.ai.employee.section_reads import section_read_tools
from services.ai.employee.name_change_actions import record_name_change_requests
from services.employee.name_change import list_pending_name_change_requests
from services.ai.employee.section_tools import section_tools
from services.ai.employee.self_service_mutations import (
    SUBMIT_NAME_CHANGE_REQUEST,
    UPDATE_OWN_CONTACT,
)
from services.employee.name_change import (
    approve_name_change,
    reject_name_change,
)
from services.ai.employee.full_profile import own_full_profile
from services.ai.employee.own_record import own_record_label
from services.ai.errors import rollback_session, tool_result
from services.employee.ai_payload_validation import validated_contact_payload
from services.personal_info import not_deleted, profile_completeness, resolve_employee, work_email_for


PROFILE_UNAVAILABLE = "The employee profile could not be read."
COMPLETENESS_UNAVAILABLE = "The profile completeness could not be read."
JOB_ROLE_UNAVAILABLE = "The job role could not be read."
AMBIGUOUS_EMPLOYEE = "Multiple employee records exist for this user"
AMBIGUOUS_JOB_ROLE = "Multiple job roles exist for this employee"


class ProfileArguments(BaseModel):
    """Optional employee code. The signed-in user is never accepted here."""

    model_config = ConfigDict(extra="forbid")

    employee_code: Optional[int] = Field(default=None, ge=1)


class JoiningDateArguments(BaseModel):
    """The employee record and joining date. The actor is not accepted."""

    model_config = ConfigDict(extra="forbid")

    job_code: UUID
    date_of_joining: Optional[date]


class LastWorkingDateArguments(BaseModel):
    """The employee record and last working date. The actor is not accepted."""

    model_config = ConfigDict(extra="forbid")

    job_code: UUID
    last_working_date: Optional[date]


class ReportingManagerArguments(BaseModel):
    """The employee record and reporting manager. The actor is not accepted."""

    model_config = ConfigDict(extra="forbid")

    job_code: UUID
    reporting_manager_user_id: Optional[UUID]


class EmptyArguments(BaseModel):
    """No model-supplied identity. The signed-in user is the only subject."""

    model_config = ConfigDict(extra="forbid")


class OwnContactUpdateArguments(BaseModel):
    """Approved self-service contact fields only. Identity is not accepted."""

    model_config = ConfigDict(extra="forbid")

    personal_email: Optional[EmailStr] = None
    mobile_number: Optional[str] = None
    alternate_contact_number: Optional[str] = None
    current_address_line1: Optional[str] = None
    current_address_line2: Optional[str] = None
    current_city: Optional[str] = None
    current_state: Optional[str] = None
    current_country: Optional[str] = None
    current_postal_code: Optional[str] = None
    same_as_current: Optional[bool] = None
    permanent_address_line1: Optional[str] = None
    permanent_address_line2: Optional[str] = None
    permanent_city: Optional[str] = None
    permanent_state: Optional[str] = None
    permanent_country: Optional[str] = None
    permanent_postal_code: Optional[str] = None

    @field_validator("mobile_number")
    @classmethod
    def mobile_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_primary_phone(value)

    @field_validator("alternate_contact_number")
    @classmethod
    def alternate_ok(cls, value: Optional[str]) -> Optional[str]:
        return validate_alternate_phone(value)

    @field_validator("current_postal_code", "permanent_postal_code")
    @classmethod
    def postal_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_postal(value)

class NameChangeDecisionArguments(BaseModel):
    """HR decision for a specific pending request."""

    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    decision_note: Optional[str] = None

class NameChangeRequestArguments(BaseModel):
    """Proposed legal name. The signed-in user is the only subject."""

    model_config = ConfigDict(extra="forbid")

    first_name: str
    last_name: str
    middle_name: Optional[str] = None
    employee_note: Optional[str] = None


def assistant_profile(employee, work_email: Optional[str]) -> dict:
    """Name and work identity only. Health, family, and file details stay out."""
    return {
        "employee_code": employee.employee_code,
        "full_name": employee.full_name,
        "first_name": employee.first_name,
        "middle_name": employee.middle_name,
        "last_name": employee.last_name,
        "work_email": work_email,
    }


def assistant_completeness(result: dict) -> dict:
    """Completion percentage and missing section names only."""
    return {
        "percent": result["percent"],
        "missing": list(result["missing"]),
    }


def _one_row(rows, message: str):
    """Return the only row, or refuse when the authenticated user has several."""
    found = list(rows)
    if len(found) > 1:
        raise HTTPException(status_code=409, detail=message)
    return found[0] if found else None


def own_job_role(current_user: dict, db) -> dict:
    """Read the signed-in user's job title and responsibilities.

    Deleted employee rows are excluded with the same ``not_deleted`` rule as
    profile reads: a false or null flag remains visible. More than one
    visible employee row, or more than one role for that job, is a conflict.
    The member id always comes from the request.
    """
    employee = _one_row(
        db.query(nc_EmployeeDetails)
        .filter(
            nc_EmployeeDetails.user_id == current_user["member_id"],
            not_deleted(nc_EmployeeDetails.deleted),
        )
        .limit(2)
        .all(),
        AMBIGUOUS_EMPLOYEE,
    )
    role = None
    if employee is not None:
        role = _one_row(
            db.query(nc_job_role)
            .filter(nc_job_role.job_code == employee.job_code)
            .limit(2)
            .all(),
            AMBIGUOUS_JOB_ROLE,
        )
    return {
        "job_title": None if role is None else role.job_role,
        "responsibilities": None if role is None else role.job_responsiblities,
    }


def _hr_updates_allowed(current_user: dict, db) -> bool:
    """Register employment updates only for an active access-level 5 user."""
    # Request sessions have no login attribute. Test doubles expose the
    # already loaded login so registration does not consume their query queue.
    login = getattr(db, "user", None)
    if login is not None and hasattr(login, "accessLevel"):
        return login.deleted is False and login.accessLevel == security.HR_ADMIN
    try:
        security.require_roles(current_user, db, (security.HR_ADMIN,))
    except HTTPException:
        return False
    except Exception:
        rollback_session(db)
        return False
    return True


def _commit_name_change_decision(db, decide):
    """Run one HR name-change decision from chat and commit it before success.

    The approve and reject chat tools act immediately, so the tool is the
    transaction owner for that decision, as the REST routes in
    ``endpoints/self_service.py`` are for theirs. The service stages the
    name, status, audit and notification rows without committing, and the
    request session's ``get_db`` only closes, so without this commit the
    decision is discarded. Other tools in the same turn stage no writes on
    the request session (proposals use their own session, prechecks roll
    back their savepoints), so this commit carries only the decision.

    A failed decision or commit propagates to ``tool_result``, which rolls
    the session back and reports the failure instead of success.
    """
    result = decide()
    db.commit()
    return result


def _propose_employment(db, member_id, tool_name, arguments, preview, unavailable):
    def _propose():
        security.require_roles({"member_id": str(member_id)}, db, (security.HR_ADMIN,))
        propose_confirmation(
            member_id=member_id,
            conversation_id=require_conversation_id(),
            tool_name=tool_name,
            arguments=arguments,
            preview=preview,
        )
        return {"confirmation_required": True, "preview": preview}

    return tool_result(db, _propose, unavailable)


def employee_tools(current_user: dict, db) -> list:
    """Return the employee reads. HR updates are added only for access level 5."""

    @tool("view_employee_profile", args_schema=ProfileArguments)
    def view_employee_profile(employee_code: Optional[int] = None) -> str:
        """Read the name and work email of an employee the signed-in user may see."""

        def _read():
            employee = resolve_employee(current_user, db, employee_code)
            return assistant_profile(employee, work_email_for(db, employee))

        return tool_result(db, _read, PROFILE_UNAVAILABLE)

    @tool("read_profile_completeness", args_schema=ProfileArguments)
    def read_profile_completeness(employee_code: Optional[int] = None) -> str:
        """Read the completion percentage and missing sections the signed-in user may see."""

        def _read():
            employee = resolve_employee(current_user, db, employee_code)
            return assistant_completeness(profile_completeness(db, employee))

        return tool_result(db, _read, COMPLETENESS_UNAVAILABLE)

    @tool("read_my_full_profile", args_schema=EmptyArguments)
    def read_my_full_profile() -> str:
        """Read the signed-in user's complete profile: personal, job, contact, emergency
        contacts, education, previous employment, and counts of family and nominees.

        Use this for 'show my profile' or 'my details'. Own data only; no bank or ID numbers.
        """

        def _read():
            return own_full_profile(db, current_user)

        return tool_result(db, _read, PROFILE_UNAVAILABLE)

    @tool("read_job_role", args_schema=EmptyArguments)
    def read_job_role() -> str:
        """Read the signed-in user's job title and responsibilities."""

        def _read():
            return own_job_role(current_user, db)

        return tool_result(db, _read, JOB_ROLE_UNAVAILABLE)

    member_id = UUID(str(current_user["member_id"]))

    @tool("propose_update_own_contact", args_schema=OwnContactUpdateArguments)
    def propose_update_own_contact(
        personal_email: Optional[str] = None,
        mobile_number: Optional[str] = None,
        alternate_contact_number: Optional[str] = None,
        current_address_line1: Optional[str] = None,
        current_address_line2: Optional[str] = None,
        current_city: Optional[str] = None,
        current_state: Optional[str] = None,
        current_country: Optional[str] = None,
        current_postal_code: Optional[str] = None,
        same_as_current: Optional[bool] = None,
        permanent_address_line1: Optional[str] = None,
        permanent_address_line2: Optional[str] = None,
        permanent_city: Optional[str] = None,
        permanent_state: Optional[str] = None,
        permanent_country: Optional[str] = None,
        permanent_postal_code: Optional[str] = None,
    ) -> str:
        """Prepare an update to the signed-in user's OWN phone, personal email, or address. Does not write it.
        Never use this for another employee: HR uses propose_update_employee_details for that."""

        arguments = {
            key: value
            for key, value in {
                "personal_email": personal_email,
                "mobile_number": mobile_number,
                "alternate_contact_number": alternate_contact_number,
                "current_address_line1": current_address_line1,
                "current_address_line2": current_address_line2,
                "current_city": current_city,
                "current_state": current_state,
                "current_country": current_country,
                "current_postal_code": current_postal_code,
                "same_as_current": same_as_current,
                "permanent_address_line1": permanent_address_line1,
                "permanent_address_line2": permanent_address_line2,
                "permanent_city": permanent_city,
                "permanent_state": permanent_state,
                "permanent_country": permanent_country,
                "permanent_postal_code": permanent_postal_code,
            }.items()
            if value is not None
        }
        if not arguments:
            return "Provide at least one contact field to update."

        def _propose():
            # Validate the exact submitted values before issuing a confirmation token.
            cleaned = validated_contact_payload(arguments)
            serializable = {
                key: (value.isoformat() if hasattr(value, "isoformat") else value)
                for key, value in cleaned.items()
            }
            preview = {"action": UPDATE_OWN_CONTACT, "whose_record": own_record_label(member_id, db), **serializable}
            propose_confirmation(
                member_id=member_id,
                conversation_id=require_conversation_id(),
                tool_name=UPDATE_OWN_CONTACT,
                arguments=serializable,
                preview=preview,
            )
            return {"confirmation_required": True, "preview": preview}

        return tool_result(db, _propose, "The contact update could not be prepared.")

    @tool("propose_name_change_request", args_schema=NameChangeRequestArguments)
    def propose_name_change_request(
        first_name: str,
        last_name: str,
        middle_name: Optional[str] = None,
        employee_note: Optional[str] = None,
    ) -> str:
        """Prepare a legal name-change request for HR review. Does not change the live name."""

        arguments = {
            "first_name": first_name,
            "last_name": last_name,
            "middle_name": middle_name,
            "employee_note": employee_note,
        }
        preview = {"action": SUBMIT_NAME_CHANGE_REQUEST, **arguments}

        def _propose():
            propose_confirmation(
                member_id=member_id,
                conversation_id=require_conversation_id(),
                tool_name=SUBMIT_NAME_CHANGE_REQUEST,
                arguments=arguments,
                preview=preview,
            )
            return {"confirmation_required": True, "preview": preview}

        return tool_result(db, _propose, "The name-change request could not be prepared.")

    @tool("offer_profile_photo_upload", args_schema=EmptyArguments)
    def offer_profile_photo_upload() -> str:
        """Show an Upload photo button so the signed-in user can add or change their own profile photo.

        Call this whenever the user asks to add, upload, change or update their profile photo or picture.
        You cannot receive images yourself; the button uploads a JPG, PNG or WEBP file (up to the size limit)
        for the signed-in user only. Tell the user to press the Upload photo button below.
        """
        from services.ai.employee.photo_action import record_photo_action

        record_photo_action()
        return tool_result(db, lambda: {"upload_button_shown": True, "accepted_types": ["jpg", "png", "webp"]}, PROFILE_UNAVAILABLE)

    tools = [
        view_employee_profile,
        read_my_full_profile,
        offer_profile_photo_upload,
        read_profile_completeness,
        read_job_role,
        propose_update_own_contact,
        propose_name_change_request,
        *section_read_tools(current_user, db),
        *section_tools(current_user, db),
    ]
    if not _hr_updates_allowed(current_user, db):
        return tools
    @tool("approve_name_change_request", args_schema=NameChangeDecisionArguments)
    def approve_name_change_request_tool(
        request_id: UUID,
        decision_note: Optional[str] = None,
    ) -> str:
        """Immediately approve a pending legal name-change request as HR Admin."""

        def _approve():
            request = _commit_name_change_decision(
                db,
                lambda: approve_name_change(
                    db,
                    current_user=current_user,
                    request_id=request_id,
                    decision_note=decision_note,
                ),
            )
            return {
                "message": "Name-change request approved.",
                "request": request,
            }

        return tool_result(
            db,
            _approve,
            "The name-change request could not be approved.",
        )

    @tool("reject_name_change_request", args_schema=NameChangeDecisionArguments)
    def reject_name_change_request_tool(
        request_id: UUID,
        decision_note: Optional[str] = None,
    ) -> str:
        """Immediately reject a pending legal name-change request as HR Admin."""

        def _reject():
            request = _commit_name_change_decision(
                db,
                lambda: reject_name_change(
                    db,
                    current_user=current_user,
                    request_id=request_id,
                    decision_note=decision_note,
                ),
            )
            return {
                "message": "Name-change request rejected.",
                "request": request,
            }

        return tool_result(
            db,
            _reject,
            "The name-change request could not be rejected.",
        )

    tools.extend([
        approve_name_change_request_tool,
        reject_name_change_request_tool,
    ])
    @tool("list_pending_name_change_requests", args_schema=EmptyArguments)
    def list_pending_name_change_requests_tool() -> str:
        """List pending legal name-change requests for HR review."""

        def _read():
            requests = list_pending_name_change_requests(
                db,
                current_user=current_user,
            )
            record_name_change_requests({"requests": requests})
            return {"requests": requests, "count": len(requests)}

        return tool_result(
            db,
            _read,
            "Pending name-change requests could not be loaded.",
        )

    tools.append(list_pending_name_change_requests_tool)
    @tool("propose_joining_date", args_schema=JoiningDateArguments)
    def propose_joining_date(job_code: UUID, date_of_joining: Optional[date]) -> str:
        """Prepare an HR update of an employee's joining date. This does not write it."""
        arguments = {
            "job_code": str(job_code),
            "date_of_joining": None if date_of_joining is None else date_of_joining.isoformat(),
        }
        preview = {"action": SET_JOINING_DATE, **arguments}
        return _propose_employment(
            db,
            member_id,
            SET_JOINING_DATE,
            arguments,
            preview,
            "The joining date could not be prepared.",
        )

    @tool("propose_last_working_date", args_schema=LastWorkingDateArguments)
    def propose_last_working_date(job_code: UUID, last_working_date: Optional[date]) -> str:
        """Prepare an HR update of an employee's last working date. This does not write it."""
        arguments = {
            "job_code": str(job_code),
            "last_working_date": None if last_working_date is None else last_working_date.isoformat(),
        }
        preview = {"action": SET_LAST_WORKING_DATE, **arguments}
        return _propose_employment(
            db,
            member_id,
            SET_LAST_WORKING_DATE,
            arguments,
            preview,
            "The last working date could not be prepared.",
        )

    @tool("propose_reporting_manager", args_schema=ReportingManagerArguments)
    def propose_reporting_manager(
        job_code: UUID,
        reporting_manager_user_id: Optional[UUID],
    ) -> str:
        """Prepare an HR update of an employee's reporting manager. This does not write it."""
        arguments = {
            "job_code": str(job_code),
            "reporting_manager_user_id": None
            if reporting_manager_user_id is None
            else str(reporting_manager_user_id),
        }
        preview = {"action": SET_REPORTING_MANAGER, **arguments}
        return _propose_employment(
            db,
            member_id,
            SET_REPORTING_MANAGER,
            arguments,
            preview,
            "The reporting manager could not be prepared.",
        )

    tools.extend([
        propose_joining_date,
        propose_last_working_date,
        propose_reporting_manager,
    ])
    return tools
