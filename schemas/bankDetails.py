
from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional
from datetime import date
import re
from pydantic import BaseModel, StringConstraints
from typing_extensions import Annotated



# # ---------------------------Bank details-------------


class postBankDetails(BaseModel):
    
    employee_code: int
    bankName: str
    accountNumber : int
    uan_number: int
    pan_number: str



