
from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional
from datetime import date
import re
from pydantic import BaseModel, StringConstraints
from typing_extensions import Annotated



# # ---------------------------Bank details-------------


class compensationDetails(BaseModel):
    
    employee_code : str

    basic_salary : int
    hra : int
    special_allowance : int
    bonus : int
    pf : int
    professional_tax : int
    tds : int
    net_pay : int 

    # uuid of user who created the entry in the table.
    created_by : UUID4
    # UUID of user who updated the entry into the table.
    updated_by : UUID4


class addCompensationDetails(BaseModel):
    employee_code : int
    basic_salary : int
    hra : int
    special_allowance : int
    bonus : int
    pf : int
    professional_tax : int
    tds : int
    net_pay : int 



class updateCompensationDetails(BaseModel):
    employee_code : str
    job_code : UUID4
    basic_salary : int
    hra : int
    special_allowance : int
    bonus : int
    pf : int
    professional_tax : int
    tds : int
    net_pay : int 


class getMemberCompensationDetails(BaseModel):
    job_code: str
