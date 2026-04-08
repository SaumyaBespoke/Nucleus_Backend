from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from datetime import datetime
from typing import Optional, List, Union
import security
from database import get_db
from models.employeeDetails import nc_EmployeeDetails
from models.bankDetails import nc_BankDetails
from models.compensationDetails import nc_CompensationDetails
from models.payslip import nc_payslip
from models.user import nc_user
from schemas.payslip import Payslip
from schemas.apiResponses import GetAllPayslipsResponse, MessageResponse, PayslipListItem
from pathlib import Path

router = APIRouter()
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# ---------------------------Payslip---------------------------


@router.post("/addPayslip")
def addPayslip(
    payslip: Payslip,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        new_payslip = nc_payslip(
            job_code = payslip.job_code,
            payslip_name = payslip.payslip_name,
            payslip_status = 1, #(active = 1, inactive = 2)
            payslip_month = payslip.payslip_month,
            payslip_year = payslip.payslip_year,
            payslip_file_path = payslip.payslip_file_path,
            created_by = current_user["member_id"]
        )
        db.add(new_payslip)
        db.commit()
        return {
            "status": "success",
            "message": "Payslip added successfully",
            "payslip_code": str(new_payslip.payslip_code)
        }
    

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding payslip: {str(e)}"
        )

# ---------------------------Get Payslip---------------------------

@router.get("/getPayslip")
def getPayslip(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        payslips = db.query(nc_payslip).filter(nc_payslip.job_code == current_user["member_id"]).all()
        return {
            "status": "success",
            "message": "Payslip fetched successfully",
            "payslips": payslips
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error fetching payslip: {str(e)}"
        )


@router.get("/downloadFile")
def downloadFile(
    file_path: str = Query(..., description="Absolute or project-relative file path"),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """
    Download a file from an explicit path.
    Security guard: path must resolve inside repository root.
    """
    _ = (current_user, db)
    try:
        requested = Path(file_path)
        resolved = requested.resolve() if requested.is_absolute() else (PROJECT_ROOT / requested).resolve()

        # Prevent downloading arbitrary files outside project workspace.
        if PROJECT_ROOT not in resolved.parents and resolved != PROJECT_ROOT:
            raise HTTPException(status_code=403, detail="Access denied for requested path")

        if not resolved.exists() or not resolved.is_file():
            raise HTTPException(status_code=404, detail="File not found")

        return FileResponse(
            path=str(resolved),
            filename=resolved.name,
            media_type="application/octet-stream",
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid file path")