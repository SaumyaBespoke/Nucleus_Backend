from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional


class jobPosting(BaseModel):
    postingName: str
    postingLocation: str
    expRequired: int
    lowestSalaryRange: int
    highestSalaryRange: int
    postedBy: Optional[UUID4] = None 
    

class inactivatePosting(BaseModel):
    job_id: UUID4



class activatePosting(BaseModel):
    job_id: UUID4