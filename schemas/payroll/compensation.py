from datetime import date
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, UUID4


class CreateCompensationVersionRequest(BaseModel):
    """Payroll Admin input for one employee's new compensation version."""

    model_config = ConfigDict(extra="forbid")

    employee_user_id: UUID4
    effective_from: date
    annual_ctc: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    currency_code: str = Field(default="INR", pattern=r"^[A-Z]{3}$")
    basic_salary: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    hra: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    special_allowance: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    bonus: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    pf_applicable: bool
    employee_pf: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    employer_pf: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    professional_tax_state: Optional[str] = Field(default=None, max_length=50)
    professional_tax: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    salary_revision_reason: Optional[str] = Field(default=None, max_length=500)

class CompensationVersionItem(BaseModel):
    compensation_code: str
    employee_user_id: str
    effective_from: date
    effective_to: Optional[date] = None
    annual_ctc: Decimal
    currency_code: str
    basic_salary: Decimal
    hra: Decimal
    special_allowance: Decimal
    bonus: Decimal
    pf_applicable: Optional[bool] = None
    employee_pf: Decimal
    employer_pf: Decimal
    professional_tax_state: Optional[str] = None
    professional_tax: Decimal
    salary_revision_reason: Optional[str] = None


class CreateCompensationVersionResponse(BaseModel):
    status: str
    message: str
    compensation: CompensationVersionItem


class CompensationHistoryResponse(BaseModel):
    status: str
    message: str
    employee_user_id: str
    total: int
    offset: int
    limit: int
    compensation_versions: List[CompensationVersionItem]
