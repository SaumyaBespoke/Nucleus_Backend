from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from datetime import datetime
from typing import Optional, List, Union
import security
from database import get_db
from models.employeeDetails import nc_EmployeeDetails
from models.bankDetails import nc_BankDetails
from models.compensationDetails import nc_CompensationDetails
from models.user import nc_user
from schemas.apiResponses import GetAllPayslipsResponse, MessageResponse, PayslipListItem

router = APIRouter()


# -------------------- get payslip details ------------------------------

@router.get("/getAllPayslips", response_model=Union[GetAllPayslipsResponse, MessageResponse])
def getAllPayslips(
    employee_id: Optional[str] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        requester = db.query(nc_user).filter(nc_user.user_id == current_user["member_id"]).first()
        if not requester:
            raise HTTPException(status_code=401, detail="Invalid user")

        target_member_id = current_user["member_id"]
        if employee_id:
            if requester.accessLevel not in (2, 3):
                raise HTTPException(status_code=403, detail="Access denied")
            target_member_id = employee_id

        checkExistance = db.query(nc_EmployeeDetails).filter(
            nc_EmployeeDetails.user_id == target_member_id,
            nc_EmployeeDetails.deleted.is_(False)
        ).first()
        
        if not checkExistance:
            # check if the member is a valid user?
            return {
                "message": "member details does not exist"
            }
        
        result = (
            db.query(nc_EmployeeDetails, nc_CompensationDetails,nc_BankDetails)
            .join(nc_EmployeeDetails, nc_CompensationDetails.employee_code == nc_EmployeeDetails.employee_code)
            .join(nc_BankDetails, nc_BankDetails.employee_code == nc_EmployeeDetails.employee_code)
            .filter(
                nc_EmployeeDetails.deleted.is_(False),
                nc_EmployeeDetails.user_id == target_member_id
            )
            .all()
        )
        
        
        response = []
        for employeeDetails, comp, bank in result:
            period = (
                comp.crdate_time.strftime("%Y-%m")
                if comp.crdate_time else datetime.now().strftime("%Y-%m")
            )
            response.append({
                "id": str(comp.tid),
                "period": period,
                "file_name": f"payslip_{period}.pdf",
                "generated_at": comp.crdate_time.isoformat() if comp.crdate_time else None,
                "employeeDetails": employeeDetails.__dict__,
                "compensation": comp.__dict__,
                "bank": bank.__dict__
            })
            
        return {
            "status": "success",
            "message": "compensation details are as follows",
            "response": response
        }

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting compensation details: {str(e)}"
        )


@router.get("/payslips", response_model=List[PayslipListItem])
def list_payslips(
    employee_id: Optional[str] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    """
    Frontend-facing payslip list endpoint.
    Returns an array with id/period/file_name/generated_at.
    """
    payload = getAllPayslips(employee_id=employee_id, current_user=current_user, db=db)
    if isinstance(payload, dict) and payload.get("status") == "success":
        return payload.get("response", [])
    return []


@router.get("/payslips/{payslip_id}/download")
def download_payslip(
    payslip_id: str,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    """
    Placeholder download endpoint.
    This branch currently has no generated files persisted per payslip id,
    so we return 404 with a clear message until generation/storage is added.
    """
    _ = (payslip_id, current_user, db)
    raise HTTPException(
        status_code=404,
        detail="Payslip download not available yet for this environment."
    )
