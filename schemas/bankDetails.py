from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from schemas.common import require_any
from schemas.lookups import ACCOUNT_TYPES, validate_account_number, validate_ifsc


class BankCreate(BaseModel):
    bankName: str = Field(min_length=1, max_length=100)
    accountNumber: str
    ifsc: str
    branch_name: Optional[str] = Field(default=None, max_length=100)
    account_type: str
    account_holder_name: str = Field(min_length=1, max_length=100)

    @field_validator("accountNumber")
    @classmethod
    def account_ok(cls, value: str) -> str:
        return validate_account_number(value)

    @field_validator("ifsc")
    @classmethod
    def ifsc_ok(cls, value: str) -> str:
        return validate_ifsc(value)

    @field_validator("account_type")
    @classmethod
    def type_ok(cls, value: str) -> str:
        if value not in ACCOUNT_TYPES:
            raise ValueError("account_type must be savings or current")
        return value


class BankUpdate(BaseModel):
    bankName: Optional[str] = Field(default=None, max_length=100)
    accountNumber: Optional[str] = None
    ifsc: Optional[str] = None
    branch_name: Optional[str] = Field(default=None, max_length=100)
    account_type: Optional[str] = None
    account_holder_name: Optional[str] = Field(default=None, max_length=100)

    @field_validator("accountNumber")
    @classmethod
    def account_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_account_number(value)

    @field_validator("ifsc")
    @classmethod
    def ifsc_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_ifsc(value)

    @field_validator("account_type")
    @classmethod
    def type_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if value not in ACCOUNT_TYPES:
            raise ValueError("account_type must be savings or current")
        return value

    @model_validator(mode="after")
    def at_least_one(self):
        return require_any(self)


class BankData(BaseModel):
    tid: str
    employee_code: int
    job_code: str
    bankName: Optional[str] = None
    accountNumber: Optional[str] = None
    ifsc: Optional[str] = None
    branch_name: Optional[str] = None
    account_type: Optional[str] = None
    account_holder_name: Optional[str] = None
    pan_number: Optional[str] = None
    uan_number: Optional[str] = None


class BankWriteResponse(BaseModel):
    status: str
    message: str
    member_id: str
    job_code: str


class BankListResponse(BaseModel):
    status: str
    message: Optional[str] = None
    bankDetails: list[BankData]
