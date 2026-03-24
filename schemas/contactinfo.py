from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional
from datetime import date
import re
from pydantic import BaseModel, StringConstraints
from typing_extensions import Annotated



# # ---------------------------Contact information-------------


PhoneNumber = Annotated[
    str,
    StringConstraints(pattern=r"^(\+91)?[6-9]\d{9}$")
]

class UserCreate(BaseModel):
    phone_number: PhoneNumber


class contactinfo(BaseModel):
    
    personal_email: EmailStr
    mobile_number : PhoneNumber
    alternate_contact_number : PhoneNumber

    # Current Address
    current_address_line1 : str
    current_address_line2 : str
    current_city : str
    current_state : str
    current_country : str
    current_postal_code : int

    # Permanent Address
    permanent_address_line1 : str
    permanent_address_line2 : str
    permanent_city : str
    permanent_state : str
    permanent_country : str
    permanent_postal_code : int

    emergency_contact_name : str
    emergency_contact_relationship : str
    emergency_contact_number : PhoneNumber

    preferred_communication_language : str




