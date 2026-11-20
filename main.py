
from contextlib import asynccontextmanager

from fastapi import FastAPI

from endpoints import (
    bankDetails,
    client,
    contactinfo,
    education,
    emergencyContact,
    employeeDetails,
    employeeDocument,
    familyDetails,
    identification,
    job_posting,
    jobDetails,
    leaves,
    leave_hr,
    nominee,
    notifications,
    onlinePresence,
    previousEmployment,
    profileCompleteness,
    project,
    referral,
    user,
)
from endpoints.ai import assistant as nucleus_assistant
from endpoints.ai import payslip as payslip_ai
from endpoints.payroll import (
    admin_payslip_queue,
    compensation as payroll_compensation,
    employee_payslips,
    notifications as payroll_notifications,
    payslips as payroll_payslips,
    runs as payroll_run,
    tax as payroll_tax,
)
from error_handling import register_exception_handlers


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start and stop the application. Schema changes are not applied here."""
    yield


app = FastAPI(lifespan=lifespan)
register_exception_handlers(app)


@app.get("/")
def read_root():
    return {"message": "FastAPI is working!"}


app.include_router(familyDetails.router, prefix="/api/1.0", tags=["familyDetails"])
app.include_router(contactinfo.router, prefix="/api/1.0", tags=["employeeContactInfo"])
app.include_router(employeeDetails.router, prefix="/api/1.0", tags=["employeeProfile"])
app.include_router(referral.router, prefix="/api/1.0", tags=["referrals"])
app.include_router(job_posting.router, prefix="/api/1.0", tags=["jobPosting"])
app.include_router(user.router, prefix="/api/1.0", tags=["users"])
app.include_router(bankDetails.router, prefix="/api/1.0", tags=["bankDetails"])
app.include_router(payroll_compensation.router, prefix="/api/1.0", tags=["payrollCompensation"])
app.include_router(payroll_tax.router, prefix="/api/1.0", tags=["payrollTax"])
app.include_router(payroll_notifications.router, prefix="/api/1.0", tags=["payrollNotifications"])
app.include_router(payroll_run.router, prefix="/api/1.0", tags=["payrollRuns"])
app.include_router(payroll_payslips.router, prefix="/api/1.0", tags=["payslip"])
app.include_router(admin_payslip_queue.router, prefix="/api/1.0", tags=["payslip"])
app.include_router(employee_payslips.router, prefix="/api/1.0", tags=["payslip"])
app.include_router(payslip_ai.router, prefix="/api/1.0", tags=["payslipAi"])
app.include_router(nucleus_assistant.router, prefix="/api/1.0", tags=["nucleusAi"])
app.include_router(client.router, prefix="/api/1.0", tags=["clients"])
app.include_router(project.router, prefix="/api/1.0", tags=["projects"])
app.include_router(jobDetails.router, prefix="/api/1.0", tags=["jobCodeDetails"])

# Leave Management
app.include_router(leaves.router, prefix="/api/1.0", tags=["leaves"])
app.include_router(leave_hr.router, prefix="/api/1.0", tags=["leaveHr"])
app.include_router(notifications.router, prefix="/api/1.0", tags=["notifications"])

# Additional Employee Details modules
app.include_router(identification.router, prefix="/api/1.0", tags=["identification"])
app.include_router(onlinePresence.router, prefix="/api/1.0", tags=["onlinePresence"])
app.include_router(emergencyContact.router, prefix="/api/1.0", tags=["emergencyContact"])
app.include_router(education.router, prefix="/api/1.0", tags=["education"])
app.include_router(previousEmployment.router, prefix="/api/1.0", tags=["previousEmployment"])
app.include_router(nominee.router, prefix="/api/1.0", tags=["nominee"])
app.include_router(employeeDocument.router, prefix="/api/1.0", tags=["employeeDocuments"])
app.include_router(profileCompleteness.router, prefix="/api/1.0", tags=["profileCompleteness"])
