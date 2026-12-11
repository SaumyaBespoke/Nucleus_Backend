
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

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
    leave_team,
    policies,
    nominee,
    notifications,
    onlinePresence,
    previousEmployment,
    profileCompleteness,
    project,
    referral,
    self_service,
    user,
    workspace,
)
from endpoints import health
from endpoints.ai import assistant as nucleus_assistant
from endpoints.payroll import employee_payslips, payslip_metadata
import app_settings
from error_handling import register_exception_handlers


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start and stop the application. Schema changes are not applied here."""
    # Create the upload folders under FILE_STORAGE_ROOT now, so an unwritable or
    # unmounted volume stops startup instead of failing the first upload.
    from services import uploads

    uploads.ensure_storage_dirs()
    yield
    # Close pooled database connections cleanly on shutdown.
    import database

    database.engine.dispose()


# Phase 4.1: with APP_ENV=production, refuse to start on unsafe settings (weak or
# placeholder JWT_SECRET, missing or localhost-only CORS origins).
app_settings.validate_settings()

app = FastAPI(lifespan=lifespan, **app_settings.fastapi_docs_options())
register_exception_handlers(app)

# Browser clients (Next.js on localhost:3000) call the API with JSON bodies and
# Bearer tokens. That triggers an OPTIONS preflight; without CORSMiddleware the
# route returns 405 and the frontend treats the failure as "API not running".
# Origins are explicit — never combine allow_credentials with "*".
# API auth uses Authorization headers (not cross-origin cookies).
app.add_middleware(
    CORSMiddleware,
    # CORS_ALLOW_ORIGINS (comma-separated) overrides the local defaults, e.g.
    # to run a second frontend on another port.
    allow_origins=app_settings.cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept"],
    expose_headers=["Content-Disposition"],
)


@app.get("/")
def read_root():
    return {"message": "FastAPI is working!"}


# /healthz (liveness) and /readyz (database readiness), outside /api/1.0.
app.include_router(health.router, tags=["health"])


app.include_router(familyDetails.router, prefix="/api/1.0", tags=["familyDetails"])
app.include_router(contactinfo.router, prefix="/api/1.0", tags=["employeeContactInfo"])
app.include_router(employeeDetails.router, prefix="/api/1.0", tags=["employeeProfile"])
app.include_router(self_service.router, prefix="/api/1.0", tags=["employeeSelfService"])
app.include_router(referral.router, prefix="/api/1.0", tags=["referrals"])
app.include_router(job_posting.router, prefix="/api/1.0", tags=["jobPosting"])
app.include_router(user.router, prefix="/api/1.0", tags=["users"])
app.include_router(bankDetails.router, prefix="/api/1.0", tags=["bankDetails"])
app.include_router(employee_payslips.router, prefix="/api/1.0", tags=["payslip"])
app.include_router(payslip_metadata.router, prefix="/api/1.0", tags=["payroll integration"])
app.include_router(nucleus_assistant.router, prefix="/api/1.0", tags=["nucleusAi"])
app.include_router(client.router, prefix="/api/1.0", tags=["clients"])
app.include_router(project.router, prefix="/api/1.0", tags=["projects"])
app.include_router(jobDetails.router, prefix="/api/1.0", tags=["jobCodeDetails"])

# Shell: workspace, org chart, calendar, people admin
app.include_router(workspace.router, prefix="/api/1.0", tags=["workspace"])

# Leave Management
app.include_router(leaves.router, prefix="/api/1.0", tags=["leaves"])
app.include_router(leave_hr.router, prefix="/api/1.0", tags=["leaveHr"])
app.include_router(leave_team.router, prefix="/api/1.0", tags=["leaveTeam"])
app.include_router(policies.router, prefix="/api/1.0", tags=["policies"])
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
