from pydantic import BaseModel


class ProfileCompletenessResponse(BaseModel):
    status: str
    percent: int
    missing: list[str]
