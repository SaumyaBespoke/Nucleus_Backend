from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from error_handling import internal_error
from database import get_db
from models.bankDetails import nc_BankDetails
from models.employeeDetails import nc_EmployeeDetails
from schemas.bankDetails import BankCreate, BankListResponse, BankUpdate, BankWriteResponse
from services.personal_info import (
    actor_id,
    assign_secret,
    EMPLOYEE_RECORD_EDITORS,
    bank_to_dict,
    finalize_update,
    not_deleted,
    require_editor_for_other,
    resolve_employee,
    track,
)

router = APIRouter()


def _active_bank(db: Session, job_code):
    return (
        db.query(nc_BankDetails)
        .filter(nc_BankDetails.job_code == job_code, not_deleted(nc_BankDetails.deleted))
        .first()
    )


@router.post("/addBankDetails", response_model=BankWriteResponse)
def addBankDetails(
    postBankDetails: BankCreate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        require_editor_for_other(current_user, db, employee, "bank details")
        if _active_bank(db, employee.job_code):
            raise HTTPException(status_code=409, detail="bank details already exist")
        created = nc_BankDetails(
            job_code=employee.job_code,
            employee_code=employee.employee_code,
            bankName=postBankDetails.bankName,
            accountNumber=assign_account(postBankDetails.accountNumber),
            ifsc=postBankDetails.ifsc,
            branch_name=postBankDetails.branch_name,
            account_type=postBankDetails.account_type,
            account_holder_name=postBankDetails.account_holder_name,
            created_by=actor_id(current_user),
            deleted=False,
        )
        db.add(created)
        db.commit()
        return {
            "status": "success",
            "message": "Member bank details added successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(employee.job_code),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error adding bank details", exc) from exc


def assign_account(account_number: str) -> str:
    from services.personal_info import encrypt_secret
    return encrypt_secret(account_number)


@router.put("/updateBankDetails", response_model=BankWriteResponse)
def updateBankDetails(
    postBankDetails: BankUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        require_editor_for_other(current_user, db, employee, "bank details")
        current = _active_bank(db, employee.job_code)
        if current is None:
            raise HTTPException(status_code=404, detail="bank details do not exist")
        provided = postBankDetails.model_dump(exclude_unset=True)
        changed = []
        if "accountNumber" in provided:
            if assign_secret(current, "accountNumber", provided.pop("accountNumber")):
                changed.append("accountNumber")
        for field, value in provided.items():
            track(current, field, value, changed)
        finalize_update(current, changed, actor_id(current_user), "bank", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Member bank details updated successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(employee.job_code),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error updating bank details", exc) from exc


@router.get("/getBankDetails", response_model=BankListResponse)
def getBankDetails(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = _active_bank(db, employee.job_code)
        rows = [bank_to_dict(current)] if current else []
        return {"status": "success", "message": "Bank details fetched successfully", "bankDetails": rows}
    except HTTPException:
        raise
    except Exception as exc:
        raise internal_error("Error getting bank details", exc) from exc


@router.get("/getAllBankDetails", response_model=BankListResponse)
def getAllBankDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        security.require_roles(current_user, db, EMPLOYEE_RECORD_EDITORS)
        rows = (
            db.query(nc_BankDetails)
            .join(nc_EmployeeDetails, nc_BankDetails.employee_code == nc_EmployeeDetails.employee_code)
            .filter(
                not_deleted(nc_EmployeeDetails.deleted),
                not_deleted(nc_BankDetails.deleted),
            )
            .all()
        )
        return {
            "status": "success",
            "message": "bank details are as follows",
            "bankDetails": [bank_to_dict(row, mask=True) for row in rows],
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error getting bank details", exc) from exc
