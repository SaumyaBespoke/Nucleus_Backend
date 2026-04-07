from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional
from datetime import date
import re
from pydantic import BaseModel, StringConstraints
from typing_extensions import Annotated



# # ---------------------------Bank details-------------


class addClient(BaseModel):
    
    employee_code: int
    bankName: str
    accountNumber : int
    uan_number: int
    pan_number: str
    client_Name : str
    client_mail : EmailStr
    client_phone : str
    client_address :str
    client_country :str
    client_industry :str
    client_status : int
    account_manager : str

class updateClient(BaseModel):
    client_code: UUID4
    status: str

class getClient(BaseModel):
    client_code: UUID4