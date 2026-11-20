from datetime import datetime
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, Field, UUID4

class AdminPayslipListItem(BaseModel):
    """One payslip row shown in the Payroll Admin review queue."""

    payslip_code: str
    employee_user_id: str
    employee_first_name: Optional[str] = None
    employee_last_name: Optional[str] = None
    pay_period: str
    payslip_name: str
    lifecycle_status: str
    version: int
    created_at: Optional[datetime] = None
    reviewed_at: Optional[datetime] = None
    rejected_at: Optional[datetime] = None
    rejection_reason: Optional[str] = None
    published_at: Optional[datetime] = None


class AdminPayslipListResponse(BaseModel):
    status: str
    message: str
    payroll_run_code: str
    pay_period: str
    total: int
    offset: int
    limit: int
    draft_count: int
    reviewed_count: int
    rejected_count: int
    published_count: int
    payslips: List[AdminPayslipListItem]

class ReviewPayslipRequest(BaseModel):
    """Input accepted when a Payroll Admin completes a draft review."""

    payslip_code: UUID4


class ReviewPayslipResponse(BaseModel):
    status: str
    message: str
    payslip_code: str
    lifecycle_status: str
    reviewed_at: datetime


class RejectPayslipRequest(BaseModel):
    """Record why a draft payslip must be corrected before publication."""

    payslip_code: UUID4
    rejection_reason: str = Field(min_length=3, max_length=500, pattern=r".*\S.*")


class RejectPayslipResponse(BaseModel):
    status: str
    message: str
    payslip_code: str
    lifecycle_status: str
    rejected_at: datetime


class PublishPayslipRequest(BaseModel):
    """Input accepted when a Payroll Admin publishes a reviewed payslip."""

    payslip_code: UUID4


class PublishPayslipResponse(BaseModel):
    status: str
    message: str
    payslip_code: str
    lifecycle_status: str
    published_at: datetime


class CorrectionPayslipLine(BaseModel):
    """One complete, corrected earning or deduction line for a replacement payslip."""

    line_key: str = Field(min_length=1, max_length=50, pattern=r"^[a-z0-9_]+$")
    display_label: str = Field(min_length=1, max_length=100, pattern=r".*\S.*")
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)


class CorrectPayslipRequest(BaseModel):
    """Create a corrected replacement for a published payslip; never edit it in place."""

    payslip_code: UUID4
    correction_reason: str = Field(min_length=3, max_length=500, pattern=r".*\S.*")
    earnings: List[CorrectionPayslipLine] = Field(min_length=1)
    deductions: List[CorrectionPayslipLine] = Field(default_factory=list)


class CorrectPayslipResponse(BaseModel):
    status: str
    message: str
    superseded_payslip_code: str
    replacement_payslip_code: str
    version: int
    lifecycle_status: str


class ReplaceRejectedPayslipRequest(CorrectPayslipRequest):
    """Create a corrected draft that replaces a rejected, unpublished payslip."""


class ReplaceRejectedPayslipResponse(CorrectPayslipResponse):
    pass

class EmployeePayslipListItem(BaseModel):
    """The safe, employee-facing summary of one published payslip."""

    payslip_code: str
    pay_period: str
    payslip_name: str
    version: int
    published_at: Optional[datetime] = None


class EmployeePayslipListResponse(BaseModel):
    status: str
    message: str
    total: int
    offset: int
    limit: int
    payslips: List[EmployeePayslipListItem]
