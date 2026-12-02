"""Propose-only tools for own-record profile section writes."""

from __future__ import annotations

from datetime import date
from typing import Optional
from uuid import UUID

from langchain_core.tools import tool
from services.ai.employee.own_record import own_record_label
from pydantic import BaseModel, ConfigDict, Field

from services.ai.confirmation import propose_confirmation, require_conversation_id
from services.ai.employee.section_mutations import (
    ADD_OWN_EDUCATION,
    ADD_OWN_EMERGENCY,
    ADD_OWN_FAMILY,
    ADD_OWN_NOMINEE,
    ADD_OWN_PREVIOUS_EMPLOYMENT,
    DELETE_OWN_EDUCATION,
    DELETE_OWN_EMERGENCY,
    DELETE_OWN_FAMILY,
    DELETE_OWN_NOMINEE,
    DELETE_OWN_PREVIOUS_EMPLOYMENT,
    UPDATE_OWN_DEMOGRAPHICS,
    UPDATE_OWN_EDUCATION,
    UPDATE_OWN_EMERGENCY,
    UPDATE_OWN_FAMILY,
    UPDATE_OWN_NOMINEE,
    UPDATE_OWN_PREVIOUS_EMPLOYMENT,
)
from services.ai.errors import tool_result
from services.employee.ai_payload_validation import (
    validated_demographics_payload,
    validated_education_create,
    validated_education_update,
    validated_emergency_create,
    validated_emergency_update,
    validated_experience_create,
    validated_experience_update,
    validated_family_create,
    validated_family_update,
    validated_nominee_create,
    validated_nominee_update,
)


class DemographicsArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gender: Optional[str] = None
    bloodGroup: Optional[str] = None
    maritalStatus: Optional[str] = None
    spouseName: Optional[str] = None
    marriageDate: Optional[date] = None


class FamilyCreateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str
    relation_type: str
    dob: date
    gender: str
    dependent: bool = False
    phone: Optional[str] = None
    occupation: Optional[str] = None
    address: Optional[str] = None


class FamilyUpdateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: UUID
    full_name: Optional[str] = None
    relation_type: Optional[str] = None
    dob: Optional[date] = None
    gender: Optional[str] = None
    dependent: Optional[bool] = None
    phone: Optional[str] = None
    occupation: Optional[str] = None
    address: Optional[str] = None


class TidArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: UUID


class EmergencyCreateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_name: str
    relationship: str
    phone: str
    is_primary: bool = False


class EmergencyUpdateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: UUID
    contact_name: Optional[str] = None
    relationship: Optional[str] = None
    phone: Optional[str] = None
    is_primary: Optional[bool] = None


class EducationCreateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    institution: str
    degree: str
    specialization: Optional[str] = None
    start_year: int
    end_year: Optional[int] = None
    score: Optional[str] = None
    score_type: Optional[str] = None


class EducationUpdateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: UUID
    institution: Optional[str] = None
    degree: Optional[str] = None
    specialization: Optional[str] = None
    start_year: Optional[int] = None
    end_year: Optional[int] = None
    score: Optional[str] = None
    score_type: Optional[str] = None


class ExperienceCreateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employer: str
    designation: str
    start_date: date
    end_date: Optional[date] = None
    currently_working: bool = False
    location: Optional[str] = None


class ExperienceUpdateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: UUID
    employer: Optional[str] = None
    designation: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    currently_working: Optional[bool] = None
    location: Optional[str] = None


class NomineeCreateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family_tid: UUID
    scheme: str
    share_percent: int = Field(ge=1, le=100)
    guardian_name: Optional[str] = None


class NomineeUpdateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: UUID
    family_tid: Optional[UUID] = None
    scheme: Optional[str] = None
    share_percent: Optional[int] = Field(default=None, ge=1, le=100)
    guardian_name: Optional[str] = None


def _jsonable(payload: dict) -> dict:
    return {
        key: (
            value.isoformat()
            if isinstance(value, date)
            else str(value)
            if isinstance(value, UUID)
            else value
        )
        for key, value in payload.items()
        if value is not None
    }


def _propose(db, member_id, tool_name: str, arguments: dict, unavailable: str, validator=None):
    def _run():
        cleaned = validator(arguments) if validator is not None else arguments
        serializable = _jsonable(cleaned)
        preview = {"action": tool_name, "whose_record": own_record_label(member_id, db), **serializable}
        propose_confirmation(
            member_id=member_id,
            conversation_id=require_conversation_id(),
            tool_name=tool_name,
            arguments=serializable,
            preview=preview,
        )
        return {"confirmation_required": True, "preview": preview}

    return tool_result(db, _run, unavailable)


def _dump(model: BaseModel) -> dict:
    return _jsonable(model.model_dump(exclude_unset=True))


def section_tools(current_user: dict, db) -> list:
    """Own-record profile section proposals. Identity always comes from the request."""
    member_id = UUID(str(current_user["member_id"]))

    @tool("propose_update_own_demographics", args_schema=DemographicsArguments)
    def propose_update_own_demographics(
        gender: Optional[str] = None,
        bloodGroup: Optional[str] = None,
        maritalStatus: Optional[str] = None,
        spouseName: Optional[str] = None,
        marriageDate: Optional[date] = None,
    ) -> str:
        """Prepare a self-service demographics update for the signed-in employee ONLY (their own record).

        Never use this for another employee: HR uses propose_update_employee_details for that.

        Supports gender, bloodGroup (A+/A-/B+/B-/AB+/AB-/O+/O-, including spoken
        forms like 'B positive'), maritalStatus, spouseName, and marriageDate.
        Does not write until the user confirms outside this model turn.
        """
        arguments = _dump(
            DemographicsArguments(
                gender=gender,
                bloodGroup=bloodGroup,
                maritalStatus=maritalStatus,
                spouseName=spouseName,
                marriageDate=marriageDate,
            )
        )
        if not arguments:
            return "Provide at least one demographic field to update."
        return _propose(
            db,
            member_id,
            UPDATE_OWN_DEMOGRAPHICS,
            arguments,
            "Demographics could not be prepared.",
            validated_demographics_payload,
        )

    @tool("propose_add_own_family", args_schema=FamilyCreateArguments)
    def propose_add_own_family(
        full_name: str,
        relation_type: str,
        dob: date,
        gender: str,
        dependent: bool = False,
        phone: Optional[str] = None,
        occupation: Optional[str] = None,
        address: Optional[str] = None,
    ) -> str:
        """Prepare adding a family member to the signed-in user's profile. Does not write it."""
        arguments = _dump(
            FamilyCreateArguments(
                full_name=full_name,
                relation_type=relation_type,
                dob=dob,
                gender=gender,
                dependent=dependent,
                phone=phone,
                occupation=occupation,
                address=address,
            )
        )
        return _propose(
            db,
            member_id,
            ADD_OWN_FAMILY,
            arguments,
            "Family details could not be prepared.",
            validated_family_create,
        )

    @tool("propose_update_own_family", args_schema=FamilyUpdateArguments)
    def propose_update_own_family(
        tid: UUID,
        full_name: Optional[str] = None,
        relation_type: Optional[str] = None,
        dob: Optional[date] = None,
        gender: Optional[str] = None,
        dependent: Optional[bool] = None,
        phone: Optional[str] = None,
        occupation: Optional[str] = None,
        address: Optional[str] = None,
    ) -> str:
        """Prepare updating one of the signed-in user's family members. Does not write it."""
        arguments = _dump(
            FamilyUpdateArguments(
                tid=tid,
                full_name=full_name,
                relation_type=relation_type,
                dob=dob,
                gender=gender,
                dependent=dependent,
                phone=phone,
                occupation=occupation,
                address=address,
            )
        )
        return _propose(
            db,
            member_id,
            UPDATE_OWN_FAMILY,
            arguments,
            "Family update could not be prepared.",
            validated_family_update,
        )

    @tool("propose_delete_own_family", args_schema=TidArguments)
    def propose_delete_own_family(tid: UUID) -> str:
        """Prepare deleting one of the signed-in user's family members. Does not write it."""
        return _propose(
            db,
            member_id,
            DELETE_OWN_FAMILY,
            {"tid": str(tid)},
            "Family delete could not be prepared.",
        )

    @tool("propose_add_own_emergency_contact", args_schema=EmergencyCreateArguments)
    def propose_add_own_emergency_contact(
        contact_name: str,
        relationship: str,
        phone: str,
        is_primary: bool = False,
    ) -> str:
        """Prepare adding an emergency contact for the signed-in user. Does not write it."""
        arguments = _dump(
            EmergencyCreateArguments(
                contact_name=contact_name,
                relationship=relationship,
                phone=phone,
                is_primary=is_primary,
            )
        )
        return _propose(
            db,
            member_id,
            ADD_OWN_EMERGENCY,
            arguments,
            "Emergency contact could not be prepared.",
            validated_emergency_create,
        )

    @tool("propose_update_own_emergency_contact", args_schema=EmergencyUpdateArguments)
    def propose_update_own_emergency_contact(
        tid: UUID,
        contact_name: Optional[str] = None,
        relationship: Optional[str] = None,
        phone: Optional[str] = None,
        is_primary: Optional[bool] = None,
    ) -> str:
        """Prepare updating an emergency contact for the signed-in user. Does not write it."""
        arguments = _dump(
            EmergencyUpdateArguments(
                tid=tid,
                contact_name=contact_name,
                relationship=relationship,
                phone=phone,
                is_primary=is_primary,
            )
        )
        return _propose(
            db,
            member_id,
            UPDATE_OWN_EMERGENCY,
            arguments,
            "Emergency update could not be prepared.",
            validated_emergency_update,
        )

    @tool("propose_delete_own_emergency_contact", args_schema=TidArguments)
    def propose_delete_own_emergency_contact(tid: UUID) -> str:
        """Prepare deleting an emergency contact for the signed-in user. Does not write it."""
        return _propose(
            db,
            member_id,
            DELETE_OWN_EMERGENCY,
            {"tid": str(tid)},
            "Emergency delete could not be prepared.",
        )

    @tool("propose_add_own_education", args_schema=EducationCreateArguments)
    def propose_add_own_education(
        institution: str,
        degree: str,
        specialization: Optional[str] = None,
        start_year: int = 2000,
        end_year: Optional[int] = None,
        score: Optional[str] = None,
        score_type: Optional[str] = None,
    ) -> str:
        """Prepare adding an education record for the signed-in user. Does not write it. Not HR-verified."""
        arguments = _dump(
            EducationCreateArguments(
                institution=institution,
                degree=degree,
                specialization=specialization,
                start_year=start_year,
                end_year=end_year,
                score=score,
                score_type=score_type,
            )
        )
        return _propose(
            db,
            member_id,
            ADD_OWN_EDUCATION,
            arguments,
            "Education could not be prepared.",
            validated_education_create,
        )

    @tool("propose_update_own_education", args_schema=EducationUpdateArguments)
    def propose_update_own_education(
        tid: UUID,
        institution: Optional[str] = None,
        degree: Optional[str] = None,
        specialization: Optional[str] = None,
        start_year: Optional[int] = None,
        end_year: Optional[int] = None,
        score: Optional[str] = None,
        score_type: Optional[str] = None,
    ) -> str:
        """Prepare updating an education record for the signed-in user. Does not write it."""
        arguments = _dump(
            EducationUpdateArguments(
                tid=tid,
                institution=institution,
                degree=degree,
                specialization=specialization,
                start_year=start_year,
                end_year=end_year,
                score=score,
                score_type=score_type,
            )
        )
        return _propose(
            db,
            member_id,
            UPDATE_OWN_EDUCATION,
            arguments,
            "Education update could not be prepared.",
            validated_education_update,
        )

    @tool("propose_delete_own_education", args_schema=TidArguments)
    def propose_delete_own_education(tid: UUID) -> str:
        """Prepare deleting an education record for the signed-in user. Does not write it."""
        return _propose(
            db,
            member_id,
            DELETE_OWN_EDUCATION,
            {"tid": str(tid)},
            "Education delete could not be prepared.",
        )

    @tool("propose_add_own_previous_employment", args_schema=ExperienceCreateArguments)
    def propose_add_own_previous_employment(
        employer: str,
        designation: str,
        start_date: date,
        end_date: Optional[date] = None,
        currently_working: bool = False,
        location: Optional[str] = None,
    ) -> str:
        """Prepare adding previous employment for the signed-in user. Does not write it. Not HR-verified."""
        arguments = _dump(
            ExperienceCreateArguments(
                employer=employer,
                designation=designation,
                start_date=start_date,
                end_date=end_date,
                currently_working=currently_working,
                location=location,
            )
        )
        return _propose(
            db,
            member_id,
            ADD_OWN_PREVIOUS_EMPLOYMENT,
            arguments,
            "Previous employment could not be prepared.",
            validated_experience_create,
        )

    @tool("propose_update_own_previous_employment", args_schema=ExperienceUpdateArguments)
    def propose_update_own_previous_employment(
        tid: UUID,
        employer: Optional[str] = None,
        designation: Optional[str] = None,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        currently_working: Optional[bool] = None,
        location: Optional[str] = None,
    ) -> str:
        """Prepare updating previous employment for the signed-in user. Does not write it."""
        arguments = _dump(
            ExperienceUpdateArguments(
                tid=tid,
                employer=employer,
                designation=designation,
                start_date=start_date,
                end_date=end_date,
                currently_working=currently_working,
                location=location,
            )
        )
        return _propose(
            db,
            member_id,
            UPDATE_OWN_PREVIOUS_EMPLOYMENT,
            arguments,
            "Previous employment update could not be prepared.",
            validated_experience_update,
        )

    @tool("propose_delete_own_previous_employment", args_schema=TidArguments)
    def propose_delete_own_previous_employment(tid: UUID) -> str:
        """Prepare deleting previous employment for the signed-in user. Does not write it."""
        return _propose(
            db,
            member_id,
            DELETE_OWN_PREVIOUS_EMPLOYMENT,
            {"tid": str(tid)},
            "Previous employment delete could not be prepared.",
        )

    @tool("propose_add_own_nominee", args_schema=NomineeCreateArguments)
    def propose_add_own_nominee(
        family_tid: UUID,
        scheme: str,
        share_percent: int,
        guardian_name: Optional[str] = None,
    ) -> str:
        """Prepare adding a nominee linked to a family member. Does not write it."""
        arguments = _dump(
            NomineeCreateArguments(
                family_tid=family_tid,
                scheme=scheme,
                share_percent=share_percent,
                guardian_name=guardian_name,
            )
        )
        return _propose(
            db,
            member_id,
            ADD_OWN_NOMINEE,
            arguments,
            "Nominee could not be prepared.",
            validated_nominee_create,
        )

    @tool("propose_update_own_nominee", args_schema=NomineeUpdateArguments)
    def propose_update_own_nominee(
        tid: UUID,
        family_tid: Optional[UUID] = None,
        scheme: Optional[str] = None,
        share_percent: Optional[int] = None,
        guardian_name: Optional[str] = None,
    ) -> str:
        """Prepare updating a nominee for the signed-in user. Does not write it."""
        arguments = _dump(
            NomineeUpdateArguments(
                tid=tid,
                family_tid=family_tid,
                scheme=scheme,
                share_percent=share_percent,
                guardian_name=guardian_name,
            )
        )
        return _propose(
            db,
            member_id,
            UPDATE_OWN_NOMINEE,
            arguments,
            "Nominee update could not be prepared.",
            validated_nominee_update,
        )

    @tool("propose_delete_own_nominee", args_schema=TidArguments)
    def propose_delete_own_nominee(tid: UUID) -> str:
        """Prepare deleting a nominee for the signed-in user. Does not write it."""
        return _propose(
            db,
            member_id,
            DELETE_OWN_NOMINEE,
            {"tid": str(tid)},
            "Nominee delete could not be prepared.",
        )

    return [
        propose_update_own_demographics,
        propose_add_own_family,
        propose_update_own_family,
        propose_delete_own_family,
        propose_add_own_emergency_contact,
        propose_update_own_emergency_contact,
        propose_delete_own_emergency_contact,
        propose_add_own_education,
        propose_update_own_education,
        propose_delete_own_education,
        propose_add_own_previous_employment,
        propose_update_own_previous_employment,
        propose_delete_own_previous_employment,
        propose_add_own_nominee,
        propose_update_own_nominee,
        propose_delete_own_nominee,
    ]
