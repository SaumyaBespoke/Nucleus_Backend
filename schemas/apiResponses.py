from typing import Any, List, Optional
from pydantic import BaseModel


class MessageResponse(BaseModel):
    message: str


class CreateLeavesResponse(BaseModel):
    status: str
    message: str


class ApplyLeavesResponse(BaseModel):
    status: str
    message: str
    leave_request_code: str


class AssignedApprover(BaseModel):
    user_id: str
    firstName: Optional[str] = None
    lastName: Optional[str] = None


class LeaveHistoryItem(BaseModel):
    leave_request_code: str
    leave_type: Optional[str] = None
    leave_count: Optional[int] = None
    leave_comment: Optional[str] = None
    status: Optional[int] = None
    assigned_approver: Optional[AssignedApprover] = None


class LeaveHistoryResponse(BaseModel):
    status: str
    leaveHistory: List[LeaveHistoryItem]


class LeaveBalanceItem(BaseModel):
    leave_balance_code: str
    leave_type: Optional[str] = None
    leave_per_year: Optional[int] = None
    carry_forward: Optional[int] = None
    leave_used: Optional[int] = None
    status: Optional[int] = None


class LeavesCountResponse(BaseModel):
    status: str
    member_user_id: str
    leavesDetails: List[LeaveBalanceItem]


class UpdateLeavesResponse(BaseModel):
    status: str
    leave_code: str
    updatedLeaveStatus: str


class AddJobDetailsResponse(BaseModel):
    status: str
    message: str
    member_id: str
    job_TID: str


class JobRoleStatusResponse(BaseModel):
    status: str
    message: str
    job_id: str
    updated_by: Optional[str] = None


class UpdateJobCodeResponse(BaseModel):
    status: str
    message: str
    job_id: str
    updated_by: str


class GetJobDetailsResponse(BaseModel):
    status: str
    message: str
    jobDetails: Optional[dict[str, Any]] = None


class EmployeeUpsertResponse(BaseModel):
    status: str
    message: str
    member_id: str
    job_code: Optional[str] = None


class EmployeePersonalData(BaseModel):
    job_code: str
    employee_code: int
    first_name: Optional[str] = None
    middle_name: Optional[str] = None
    last_name: Optional[str] = None
    full_name: Optional[str] = None
    dob: Optional[str] = None
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    marital_status: Optional[str] = None
    nationality: Optional[str] = None
    profile_photograph: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class ViewPersonalDetailsResponse(BaseModel):
    status: str
    data: EmployeePersonalData


class PayslipListItem(BaseModel):
    id: str
    period: str
    file_name: str
    generated_at: Optional[str] = None
    employeeDetails: dict[str, Any]
    compensation: dict[str, Any]
    bank: dict[str, Any]


class GetAllPayslipsResponse(BaseModel):
    status: str
    message: str
    response: List[PayslipListItem]
