from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import os
from dotenv import load_dotenv

load_dotenv()

# Database connection
# Use environment variable for deployment, fallback to local for development
DATABASE_URL = os.getenv(
    "DATABASE_URL", 
    "postgresql://anshuanshu:anshu1406@localhost:5432/nucleus"
)

# JWT Configuration
JWT_SECRET = os.getenv("JWT_SECRET", "NucleusSoftware")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXP_MINUTES = os.getenv("JWT_EXP_MINUTES", "30")

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    """Dependency to get database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    from models.user import nc_user
    from models.job_posting import nc_job_posting
    from models.referral import nc_referral
    from models.employeeDetails import nc_EmployeeDetails
    from models.contactinfo import nc_ContactDetails
    from models.familyDetails import nc_FamilyDetails
    from models.identificationDetails import nc_Identification
    from models.onlinePresence import nc_OnlinePresence
    from models.bankDetails import nc_BankDetails
    from models.compensationDetails import nc_CompensationDetails
    from models.project import nc_project
    from models.client import nc_client
    from models.jobDetails import nc_job_role
    from models.leaves import nc_leave_balance, nc_leave_request
    from models.payslip import nc_payslip
    from models.emergencyContact import nc_EmergencyContact
    from models.education import nc_Education
    from models.previousEmployment import nc_PreviousEmployment
    from models.nominee import nc_Nominee
    from models.employeeDocument import nc_EmployeeDocument
    from models.profileChange import nc_ProfileChange

    # Create all tables
    Base.metadata.create_all(bind=engine)
    print("All database tables created successfully!")



