from contextlib import asynccontextmanager

from fastapi import FastAPI

from endpoints import employeeDetails, user, job_posting, leaves, leave_hr, notifications, referral, contactinfo, familyDetails, bankDetails, compensationDetails, payslip, client, project, jobDetails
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

app.include_router(familyDetails.router, prefix = "/api/1.0", tags=["familyDetails"])
app.include_router(contactinfo.router, prefix="/api/1.0", tags=["employeeContactInfo"])
app.include_router(employeeDetails.router, prefix="/api/1.0", tags=["employeeProfile"])
app.include_router(referral.router, prefix="/api/1.0", tags=["referrals"])
app.include_router(job_posting.router, prefix="/api/1.0", tags=["jobPosting"])
app.include_router(user.router, prefix="/api/1.0", tags=["users"])
app.include_router(bankDetails.router, prefix="/api/1.0", tags=["bankDetails"])
app.include_router(compensationDetails.router, prefix="/api/1.0", tags=["compensationDetails"])
app.include_router(payslip.router, prefix="/api/1.0", tags=["getAllPayslips"])
app.include_router(client.router, prefix="/api/1.0", tags= ["clients"])
app.include_router(project.router, prefix="/api/1.0", tags=["projects"])
app.include_router(jobDetails.router, prefix="/api/1.0", tags=["jobCodeDetails"])
app.include_router(leaves.router, prefix="/api/1.0", tags=["leaves"])
app.include_router(leave_hr.router, prefix="/api/1.0", tags=["leaveHr"])
app.include_router(notifications.router, prefix="/api/1.0", tags=["notifications"])
app.include_router(payslip.router, prefix="/api/1.0", tags=["payslip"])