from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional


class jobDetails(BaseModel):
    
    job_code : UUID4
    tid: UUID4
    job_role : str
    job_responsiblities :str
    project_code : str
    client_name : str
    status : int
    created_by : UUID4
    created_at : datetime
    updated_by : UUID4
    f1 : int
    f2 : bool
    

class inactivateJobRole(BaseModel):
    tid: UUID4

class activateJobRole(BaseModel):
    tid: UUID4

class updateJobCode(BaseModel):
    job_code: str
    tid: UUID4