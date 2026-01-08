from pydantic import BaseModel, EmailStr, UUID4
from typing import Optional
from datetime import datetime

class jobDetails(BaseModel):
    job_id: UUID4
    