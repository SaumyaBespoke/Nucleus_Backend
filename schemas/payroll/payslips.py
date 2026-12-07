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
    # Real figures for unpublished payslips under review; masked once published.
    gross_earnings: Optional[str] = None
    total_deductions: Optional[str] = None
    net_pay: Optional[str] = None
    amounts_masked: bool = False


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

class EmployeePayslipLineItem(BaseModel):
    """One earning or deduction line on an owned published payslip."""

    line_key: str
    display_label: str
    amount: Optional[str] = None
    line_type: str


class EmployeePayslipListItem(BaseModel):
    """The safe, employee-facing summary of one published payslip."""

    payslip_code: str
    pay_period: str
    payslip_name: Optional[str] = None
    version: int
    published_at: Optional[datetime] = None
    lifecycle_status: Optional[str] = None
    gross_earnings: Optional[str] = None
    total_deductions: Optional[str] = None
    net_pay: Optional[str] = None
    has_document: bool = False
    # True when the amounts above are masked. The list is always masked; the
    # owner opens getPayslipDetail or the PDF to see real figures.
    amounts_masked: bool = False


class EmployeePayslipListResponse(BaseModel):
    status: str
    message: str
    total: int
    offset: int
    limit: int
    payslips: List[EmployeePayslipListItem]


class EmployeePayslipDetailResponse(BaseModel):
    """Owned published payslip amounts and line items for chat and self-service."""

    status: str
    message: str
    payslip_code: str
    pay_period: str
    payslip_name: Optional[str] = None
    version: int
    published_at: Optional[datetime] = None
    lifecycle_status: Optional[str] = None
    gross_earnings: Optional[str] = None
    total_deductions: Optional[str] = None
    net_pay: Optional[str] = None
    has_document: bool = False
    # True for Employees, Managers and HR Admins: figures only in the PDF.
    amounts_masked: bool = False
    earnings: List[EmployeePayslipLineItem] = Field(default_factory=list)
    deductions: List[EmployeePayslipLineItem] = Field(default_factory=list)


class MissingPayslipDocumentItem(BaseModel):
    """One payslip row that has no stored PDF locator."""

    payslip_code: str
    employee_user_id: Optional[str] = None
    pay_period: Optional[str] = None
    lifecycle_status: str
    version: int
    payslip_storage_provider: Optional[str] = None
    has_local_path: bool = False
    has_drive_file_id: bool = False


class MissingPayslipDocumentResponse(BaseModel):
    status: str
    message: str
    total: int
    offset: int
    limit: int
    missing_count: int
    payslips: List[MissingPayslipDocumentItem]


class UnreadablePayslipDocumentItem(BaseModel):
    """Payslip that names a locator but whose stored PDF cannot be read."""

    payslip_code: str
    employee_user_id: Optional[str] = None
    pay_period: Optional[str] = None
    lifecycle_status: str
    version: int
    payslip_storage_provider: Optional[str] = None
    reason: str


class UnreadablePayslipDocumentResponse(BaseModel):
    status: str
    message: str
    total: int
    offset: int
    limit: int
    unreadable_count: int
    payslips: List[UnreadablePayslipDocumentItem]
