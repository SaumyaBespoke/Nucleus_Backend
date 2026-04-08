from pydantic import BaseModel, UUID4
from datetime import datetime

class Payslip(BaseModel):

    job_code : UUID4
    payslip_name : str
    payslip_status : int #(active = 1, inactive = 2)
    payslip_month : str
    payslip_year : str
    payslip_file_path : str
    created_by : UUID4