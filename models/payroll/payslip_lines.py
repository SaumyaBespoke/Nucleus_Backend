import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID

from database import Base


class nc_payslip_line(Base):
    """One earnings or deduction row printed on a stored monthly payslip."""

    __tablename__ = "nc_payslip_line"
    __table_args__ = (
        UniqueConstraint("payslip_code", "line_key", name="uq_payslip_line_key"),
        CheckConstraint("line_type IN ('earning', 'deduction')", name="ck_payslip_line_type"),
        CheckConstraint("amount >= 0", name="ck_payslip_line_amount_nonnegative"),
    )

    payslip_line_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    payslip_code = Column(UUID(as_uuid=True), ForeignKey("nc_payslip.payslip_code"), nullable=False, index=True)
    line_type = Column(String(20), nullable=False)
    line_key = Column(String(50), nullable=False)
    display_label = Column(String(100), nullable=False)
    amount = Column(Numeric(14, 2), nullable=False)
    display_order = Column(Integer, nullable=False)
    source = Column(String(30), nullable=False)
