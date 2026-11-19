from typing import Optional

from pydantic import BaseModel, field_validator, model_validator

from schemas.common import require_any
from schemas.lookups import validate_http_url


class OnlinePresenceWrite(BaseModel):
    linkedin_url: Optional[str] = None
    github_url: Optional[str] = None
    portfolio_url: Optional[str] = None
    blog_url: Optional[str] = None

    @field_validator("linkedin_url", "github_url", "portfolio_url", "blog_url")
    @classmethod
    def url_ok(cls, value: Optional[str]) -> Optional[str]:
        return validate_http_url(value)

    @model_validator(mode="after")
    def at_least_one(self):
        return require_any(self)


class OnlinePresenceData(BaseModel):
    tid: Optional[str] = None
    employee_code: int
    job_code: str
    linkedin_url: Optional[str] = None
    github_url: Optional[str] = None
    portfolio_url: Optional[str] = None
    blog_url: Optional[str] = None


class OnlinePresenceResponse(BaseModel):
    status: str
    message: str
    onlinePresence: Optional[OnlinePresenceData] = None
