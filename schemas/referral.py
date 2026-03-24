from pydantic import BaseModel, EmailStr, UUID4
from typing import Optional
from datetime import datetime

class jobDetails(BaseModel):
    ref_id: UUID4
    status: str
    
class job_id(BaseModel):
    job_id: UUID4