from pydantic import BaseModel, Field, UUID4, field_validator


# # ---------------------------leave information-------------



class leaveDetails(BaseModel):
    leave_type: str = Field(min_length=1, max_length=50)
    leave_count: int = Field(gt=0)
    leave_comment: str | None = Field(default=None, max_length=50)

    @field_validator("leave_type")
    @classmethod
    def leave_type_must_not_be_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("leave_type must not be empty")
        return stripped

    @field_validator("leave_count", mode="before")
    @classmethod
    def leave_count_must_be_an_integer(cls, value):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("leave_count must be a positive integer")
        return value


class updateLeaveDetails(BaseModel):
    leave_code: UUID4
    status: str
