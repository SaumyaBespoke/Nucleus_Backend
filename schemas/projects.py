from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional
from datetime import date
import re
from pydantic import BaseModel, StringConstraints
from typing_extensions import Annotated



# # ---------------------------Project details-------------


class addProject(BaseModel):
    project_Name : str
    project_status : str #(active = 1, inactive = 2)
    account_manager : str
    project_lead : UUID4


class updateProjectStatus(BaseModel):
    project_code: UUID4
    status: str

class updateProjectLead(BaseModel):
    project_code: UUID4
    job_code: UUID4

class getProject(BaseModel):
    project_code: str
