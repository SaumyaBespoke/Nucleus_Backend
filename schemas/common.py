from pydantic import BaseModel


def require_any(model: BaseModel, ignore: tuple[str, ...] = ()) -> BaseModel:
    provided = model.model_dump(exclude_unset=True)
    for key in ignore:
        provided.pop(key, None)
    if not provided:
        raise ValueError("At least one field is required")
    return model


class StatusResponse(BaseModel):
    status: str
    message: str
    member_id: str | None = None
    job_code: str | None = None
