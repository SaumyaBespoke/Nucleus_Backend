from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime

class memberLogin(BaseModel):
    member_email: EmailStr
    
    

