from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid

class nc_project(Base):
    __tablename__ = "nc_project"

    project_code = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )
    project_id = Column(
        Integer,
        Sequence("client_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True
    )
    project_Name = Column(String(100)) 
    project_status = Column(Integer) #(active = 1, inactive = 2)
    account_manager = Column(String(50))
    project_lead = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))

