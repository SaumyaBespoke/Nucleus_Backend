from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, UUID4, field_validator, model_validator


class CreatePayrollRunRequest(BaseModel):
    """Input accepted when Payroll Admin starts a monthly payroll run."""

    pay_period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")

    @field_validator("pay_period")
    @classmethod
    def reject_year_zero(cls, value: str) -> str:
        if value[:4] == "0000":
            raise ValueError("pay_period must use a calendar year from 0001 onwards")
        return value


class PayrollRunItem(BaseModel):
    payroll_run_code: str
    pay_period: str
    lifecycle_status: str
    created_at: Optional[datetime] = None
    published_at: Optional[datetime] = None


class CreatePayrollRunResponse(BaseModel):
    status: str
    message: str
    payroll_run: PayrollRunItem


class PayrollRunListResponse(BaseModel):
    status: str
    message: str
    total: int
    offset: int
    limit: int
    payroll_runs: List[PayrollRunItem]


class MissingPayrollEmployeeItem(BaseModel):
    employee_user_id: str
    first_name: Optional[str] = None
    last_name: Optional[str] = None


class PayrollRunCompletenessResponse(BaseModel):
    status: str
    message: str
    payroll_run_code: str
    pay_period: str
    expected_employee_count: int
    linked_payslip_count: int
    published_payslip_count: int
    missing_basis: str
    missing_employee_count: int
    offset: int
    limit: int
    missing_employees: List[MissingPayrollEmployeeItem]


class PublishPayrollRunRequest(BaseModel):
    """Input accepted when Payroll Admin batch-publishes a reviewed payroll month."""

    payroll_run_code: UUID4


class PublishPayrollRunResponse(BaseModel):
    status: str
    message: str
    payroll_run_code: str
    lifecycle_status: str
    published_payslip_count: int
    published_at: datetime


class CalculatePayrollRunRequest(BaseModel):
    """Create draft payslips and PDFs from saved salary structures."""

    model_config = ConfigDict(extra="forbid")

    payroll_run_code: UUID4
    payment_date: Optional[date] = None
    employee_user_ids: Optional[List[UUID4]] = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def employee_ids_must_be_unique(self):
        if self.employee_user_ids and len(set(self.employee_user_ids)) != len(self.employee_user_ids):
            raise ValueError("employee_user_ids must not contain duplicates")
        return self


class PayrollCalculationSkippedEmployee(BaseModel):
    employee_user_id: str
    reason: str


class CalculatePayrollRunResponse(BaseModel):
    status: str
    message: str
    payroll_run_code: str
    pay_period: str
    generated_payslip_count: int
    skipped_employees: List[PayrollCalculationSkippedEmployee] = Field(default_factory=list)


class PayrollRunSummaryResponse(BaseModel):
    """Payroll Admin's financial summary for one monthly payroll run."""

    status: str
    message: str
    payroll_run_code: str
    pay_period: str
    lifecycle_status: str
    total_payslips: int
    draft_count: int
    reviewed_count: int
    rejected_count: int
    published_count: int
    # This may differ from published_count while a published payslip has an
    # in-progress correction.  It matches the three financial totals below.
    financial_published_payslip_count: int
    gross_earnings: Decimal
    total_deductions: Decimal
    net_pay: Decimal


class PayrollAuditEventItem(BaseModel):
    audit_event_code: str
    action: str
    payroll_run_code: Optional[str] = None
    payslip_code: Optional[str] = None
    employee_user_id: Optional[str] = None
    details: dict
    created_at: datetime


class PayrollAuditEventListResponse(BaseModel):
    status: str
    message: str
    total: int
    offset: int
    limit: int
    audit_events: List[PayrollAuditEventItem]
