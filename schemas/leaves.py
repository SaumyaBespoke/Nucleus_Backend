from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional
from datetime import date
import re
from pydantic import BaseModel, StringConstraints
from typing_extensions import Annotated



# # ---------------------------leave information-------------



class leaveDetails(BaseModel):
    leave_request_code: UUID4
    leave_type: str
    leave_count: int
    leave_comment: str
    status: int #1 = Applied, 2 = Approved, 0 = Rejected
    

class updateLeaveDetails(BaseModel):
    leave_code: UUID4
    status: str