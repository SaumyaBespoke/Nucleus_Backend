from typing import Optional

from pydantic import BaseModel, UUID4
from datetime import datetime

class jobDetails(BaseModel):
    
    job_code : UUID4
    tid: UUID4
    job_role : str
    job_responsiblities :str
    project_code : str
    client_name : str
    # The handler always read client_code, which the schema lacked (every call failed).
    client_code : Optional[UUID4] = None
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