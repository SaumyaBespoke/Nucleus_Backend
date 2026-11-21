"""Authoritative payload validation for AI propose/confirm self-service writes.

Reuses the same Pydantic schemas as the HTTP self-service and section APIs.
Invalid values raise HTTP 422 and must never create a confirmation or hit the DB.
"""

from __future__ import annotations

from typing import Any, Type

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError

from schemas.education import EducationCreate, EducationUpdate
from schemas.emergencyContact import EmergencyCreate, EmergencyUpdate
from schemas.familyDetails import FamilyCreate, FamilyUpdate
from schemas.nominee import NomineeCreate, NomineeUpdate
from schemas.previousEmployment import ExperienceCreate, ExperienceUpdate
from schemas.self_service import SelfServiceContactUpdate, SelfServiceDemographicsUpdate


def _detail(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(item) for item in err.get("loc", ()) if item != "body")
        msg = str(err.get("msg", "invalid value"))
        if loc:
            parts.append(f"{loc}: {msg}")
        else:
            parts.append(msg)
    return "; ".join(parts) if parts else "Invalid request payload"


def validate_model(model_cls: Type[BaseModel], payload: dict[str, Any]) -> dict[str, Any]:
    """Validate ``payload`` with ``model_cls`` and return a cleaned dict.

    Date/UUID fields stay as native types for mutation handlers. Raises
    HTTP 422 with a clear sentence; does not invent replacement values.
    """
    try:
        model = model_cls.model_validate(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_detail(exc)) from exc
    return model.model_dump(exclude_unset=True)


def validated_contact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(SelfServiceContactUpdate, payload)


def validated_demographics_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(SelfServiceDemographicsUpdate, payload)


def validated_family_create(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(FamilyCreate, payload)


def validated_family_update(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(FamilyUpdate, payload)


def validated_emergency_create(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(EmergencyCreate, payload)


def validated_emergency_update(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(EmergencyUpdate, payload)


def validated_education_create(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(EducationCreate, payload)


def validated_education_update(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(EducationUpdate, payload)


def validated_experience_create(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(ExperienceCreate, payload)


def validated_experience_update(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(ExperienceUpdate, payload)


def validated_nominee_create(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(NomineeCreate, payload)


def validated_nominee_update(payload: dict[str, Any]) -> dict[str, Any]:
    return validate_model(NomineeUpdate, payload)
