"""Request and response contracts for annual payroll income-tax computation."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4, model_validator


class TaxSlab(BaseModel):
    model_config = ConfigDict(extra="forbid")

    up_to: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    rate: Decimal = Field(ge=0, le=1, max_digits=5, decimal_places=4)


class TaxRebate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    income_limit: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    maximum_amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    marginal_relief: bool = False


class TaxSurchargeSlab(BaseModel):
    model_config = ConfigDict(extra="forbid")

    over: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    rate: Decimal = Field(ge=0, le=1, max_digits=5, decimal_places=4)
    marginal_relief: bool = True


class TaxPolicyRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slabs: list[TaxSlab] = Field(min_length=1)
    standard_deduction: Decimal = Field(default=Decimal("0"), ge=0, max_digits=14, decimal_places=2)
    rebate: TaxRebate | None = None
    surcharge_slabs: list[TaxSurchargeSlab] = Field(default_factory=list)
    cess_rate: Decimal = Field(default=Decimal("0"), ge=0, le=1, max_digits=5, decimal_places=4)

    @model_validator(mode="after")
    def validate_slab_order(self):
        limits = [slab.up_to for slab in self.slabs]
        if limits[-1] is not None:
            raise ValueError("The final tax slab must have up_to set to null")
        if any(limit is None for limit in limits[:-1]):
            raise ValueError("Only the final tax slab may have up_to set to null")
        if any(current >= following for current, following in zip(limits[:-2], limits[1:-1])):
            raise ValueError("Tax slab limits must be in ascending order")
        return self


class CreateTaxPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tax_year: str = Field(pattern=r"^\d{4}-(\d{2})$")
    tax_regime: Literal["new", "old"] = "new"
    version: str = Field(min_length=1, max_length=30)
    effective_from: date
    effective_to: date | None = None
    rules: TaxPolicyRules

    @model_validator(mode="after")
    def validate_dates(self):
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("effective_to cannot be before effective_from")
        return self


class ActivateTaxPolicyRequest(BaseModel):
    tax_policy_code: UUID4
    # A replacement is explicit so Finance cannot accidentally deactivate the
    # current statutory policy while activating a draft.
    replace_active_policy: bool = False


class SaveEmployeeTaxProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_user_id: UUID4
    tax_year: str = Field(pattern=r"^\d{4}-(\d{2})$")
    tax_regime: Literal["new", "old"] = "new"
    employment_start_date: date | None = None
    employment_end_date: date | None = None

    @model_validator(mode="after")
    def validate_employment_dates(self):
        if self.employment_start_date and self.employment_end_date and self.employment_end_date < self.employment_start_date:
            raise ValueError("employment_end_date cannot be before employment_start_date")
        return self


class CalculateAnnualTaxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_user_id: UUID4
    tax_year: str = Field(pattern=r"^\d{4}-(\d{2})$")
    as_of_period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


class TaxComputationActionRequest(BaseModel):
    tax_computation_code: UUID4


class TaxComputationItem(BaseModel):
    tax_computation_code: str
    employee_user_id: str
    tax_year: str
    version: int
    projected_annual_income: Decimal
    taxable_income: Decimal
    projected_annual_tax: Decimal
    tds_deducted_ytd: Decimal
    remaining_tds: Decimal
    recommended_monthly_tds: Decimal
    lifecycle_status: str
    created_at: datetime | None = None
    published_at: datetime | None = None


class TaxComputationResponse(BaseModel):
    status: str
    message: str
    computation: TaxComputationItem


class TaxComputationListResponse(BaseModel):
    status: str
    message: str
    total: int
    computations: list[TaxComputationItem]
