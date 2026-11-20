from sqlalchemy import Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Integer, Numeric, Sequence, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func, text
from database import Base
import uuid


class nc_CompensationDetails(Base):
    __tablename__ = "nc_compensation_details"
    __table_args__ = (
        CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL OR effective_to >= effective_from",
            name="ck_compensation_effective_dates",
        ),
        UniqueConstraint("job_code", "effective_from", name="uq_compensation_job_effective_from"),
    )

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    tcode = Column(
        Integer,
        Sequence("compensation_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True
    )

    job_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_employee_details.job_code"),
        nullable=False
    )

    status = Column(Integer)  # 0: Inactive, 1: Active
    # Payroll stores component amounts with fixed precision. The legacy
    # net_pay column stays an integer; monthly net pay is stored on the payslip.
    basic_salary = Column(Numeric(14, 2))
    hra = Column(Numeric(14, 2))
    special_allowance = Column(Numeric(14, 2))
    bonus = Column(Numeric(14, 2), nullable=True)
    pf = Column(Numeric(14, 2), nullable=True)
    employer_pf = Column(Numeric(14, 2), nullable=True)
    professional_tax = Column(Numeric(14, 2), nullable=True)
    tds = Column(Numeric(14, 2), nullable=True)
    net_pay = Column(Integer)
    effective_from = Column(Date, nullable=True, index=True)
    effective_to = Column(Date, nullable=True)
    annual_ctc = Column(Numeric(14, 2), nullable=True)
    currency_code = Column(String(3), nullable=False, default="INR", server_default=text("'INR'"))
    pf_applicable = Column(Boolean, nullable=True)
    professional_tax_state = Column(String(50), nullable=True)
    salary_revision_reason = Column(String(500), nullable=True)
    deleted = Column(Boolean, nullable=False, default=False, server_default=text("false"))

    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))

    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
