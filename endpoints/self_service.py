"""Employee self-service contact and legal name-change routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

import security
from database import get_db
from schemas.contactinfo import ContactResponse
from schemas.name_change import (
    NameChangeCreate,
    NameChangeDecision,
    NameChangeListResponse,
    NameChangeRequestData,
    NameChangeResponse,
)
from schemas.self_service import (
    DemographicsResponse,
    SelfServiceContactUpdate,
    SelfServiceDemographicsUpdate,
)
from services.employee.name_change import (
    approve_name_change,
    list_my_name_change_requests,
    list_pending_name_change_requests,
    reject_name_change,
    serialize_name_change,
    submit_name_change_request,
)
from services.employee.self_service import (
    contact_payload_dict,
    demographics_payload_dict,
    update_own_contact,
    update_own_demographics,
)
from services.personal_info import actor_id

router = APIRouter()


@router.put("/me/contact", response_model=ContactResponse)
def update_my_contact(
    body: SelfServiceContactUpdate,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        row = update_own_contact(
            db,
            current_user=current_user,
            payload=body.model_dump(exclude_unset=True),
        )
        db.commit()
        db.refresh(row)
        return {
            "status": "success",
            "message": "Contact details updated successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(row.job_code),
            "contactInfo": contact_payload_dict(row),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating contact information: {exc}")


@router.put("/me/demographics", response_model=DemographicsResponse)
def update_my_demographics(
    body: SelfServiceDemographicsUpdate,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = update_own_demographics(
            db,
            current_user=current_user,
            payload=body.model_dump(exclude_unset=True),
        )
        db.commit()
        db.refresh(employee)
        return {
            "status": "success",
            "message": "Demographic details updated successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(employee.job_code),
            "demographics": demographics_payload_dict(employee),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating demographics: {exc}")


@router.post("/me/name-change-requests", response_model=NameChangeResponse)
def create_my_name_change_request(
    body: NameChangeCreate,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        row = submit_name_change_request(
            db,
            current_user=current_user,
            first_name=body.firstName,
            middle_name=body.middleName,
            last_name=body.lastName,
            employee_note=body.employeeNote,
        )
        db.commit()
        db.refresh(row)
        return {
            "status": "success",
            "message": "Name-change request submitted for HR review",
            "request": NameChangeRequestData.model_validate(serialize_name_change(row)),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error submitting name-change request: {exc}")


@router.get("/me/name-change-requests", response_model=NameChangeListResponse)
def get_my_name_change_requests(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    rows = list_my_name_change_requests(db, current_user=current_user)
    return {
        "status": "success",
        "requests": [NameChangeRequestData.model_validate(row) for row in rows],
    }


@router.get("/hr/name-change-requests/pending", response_model=NameChangeListResponse)
def get_pending_name_change_requests(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        rows = list_pending_name_change_requests(db, current_user=current_user)
        return {
            "status": "success",
            "requests": [NameChangeRequestData.model_validate(row) for row in rows],
        }
    except HTTPException:
        raise


@router.post(
    "/hr/name-change-requests/{request_id}/approve",
    response_model=NameChangeResponse,
)
def approve_name_change_request(
    request_id: uuid.UUID,
    body: NameChangeDecision | None = None,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        note = None if body is None else body.decisionNote
        data = approve_name_change(
            db,
            current_user=current_user,
            request_id=request_id,
            decision_note=note,
        )
        db.commit()
        return {
            "status": "success",
            "message": "Name-change request approved",
            "request": NameChangeRequestData.model_validate(data),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error approving name-change request: {exc}")


@router.post(
    "/hr/name-change-requests/{request_id}/reject",
    response_model=NameChangeResponse,
)
def reject_name_change_request(
    request_id: uuid.UUID,
    body: NameChangeDecision | None = None,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        note = None if body is None else body.decisionNote
        data = reject_name_change(
            db,
            current_user=current_user,
            request_id=request_id,
            decision_note=note,
        )
        db.commit()
        return {
            "status": "success",
            "message": "Name-change request rejected",
            "request": NameChangeRequestData.model_validate(data),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error rejecting name-change request: {exc}")
