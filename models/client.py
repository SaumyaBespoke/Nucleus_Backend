from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid

class nc_client(Base):
    __tablename__ = "nc_client"

    client_code = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )
    client_id = Column(
        Integer,
        Sequence("client_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True
    )
    client_Name = Column(String(100)) 
    client_mail = Column(String(50))
    client_phone = Column(String(13))
    client_address = Column(String(100))
    client_country = Column(String(50))
    client_industry = Column(String(50))
    client_status = Column(Integer) #(active = 1, inactive = 2)
    account_manager = Column(String(50))
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)

