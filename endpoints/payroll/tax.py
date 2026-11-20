"""Payroll Admin annual income-tax policy and computation endpoints."""

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

import security
from database import get_db
from models.employeeDetails import nc_EmployeeDetails
from models.payroll.tax import nc_annual_tax_computation, nc_employee_tax_profile, nc_tax_policy_version
from models.user import nc_user
from schemas.payroll.tax import (
    ActivateTaxPolicyRequest, CalculateAnnualTaxRequest, CreateTaxPolicyRequest,
    SaveEmployeeTaxProfileRequest, TaxComputationActionRequest, TaxComputationItem,
    TaxComputationListResponse, TaxComputationResponse,
)
from services.payroll.audit import record_payroll_event
from services.payroll.notifications import deliver_notification_emails, queue_annual_tax_published_notification
from services.payroll.tax_statement_pdf import delete_generated_tax_statement, generate_tax_statement_pdf
from services.payroll.pdf_storage import PROJECT_ROOT, PAYSLIP_STORAGE_ROOT, private_pdf_response
from services.payroll.tax_workflow import (
    active_tax_policy,
    create_policy_activation_drafts,
    create_salary_only_tax_draft,
)
from services.payroll.access import require_active_payroll_admin


router = APIRouter()


def _item(item: nc_annual_tax_computation) -> TaxComputationItem:
    return TaxComputationItem(
        tax_computation_code=str(item.tax_computation_code), employee_user_id=str(item.employee_user_id),
        tax_year=item.tax_year, version=item.version, projected_annual_income=item.projected_annual_income,
        taxable_income=item.taxable_income, projected_annual_tax=item.projected_annual_tax,
        tds_deducted_ytd=item.tds_deducted_ytd, remaining_tds=item.remaining_tds,
        recommended_monthly_tds=item.recommended_monthly_tds, lifecycle_status=item.lifecycle_status,
        created_at=item.created_at, published_at=item.published_at,
    )


def _employee(db: Session, employee_user_id: UUID) -> nc_EmployeeDetails:
    employee = db.query(nc_EmployeeDetails).filter(
        nc_EmployeeDetails.user_id == employee_user_id,
        or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None)),
    ).first()
    if not employee:
        raise HTTPException(status_code=404, detail="Active employee details not found")
    return employee


def _statement_file(computation: nc_annual_tax_computation):
    if not computation.statement_file_path:
        raise HTTPException(status_code=409, detail="Annual tax statement is unavailable")
    path = (PROJECT_ROOT / computation.statement_file_path).resolve()
    try:
        path.relative_to(PAYSLIP_STORAGE_ROOT)
    except ValueError:
        raise HTTPException(status_code=409, detail="Annual tax statement is unavailable")
    if path.suffix.lower() != ".pdf" or not path.is_file():
        raise HTTPException(status_code=409, detail="Annual tax statement is unavailable")
    return path


@router.post("/createTaxPolicy", status_code=status.HTTP_201_CREATED)
def create_tax_policy(
    request: CreateTaxPolicyRequest, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)
):
    """Save a draft annual tax policy; values require later approval to be used."""
    admin = require_active_payroll_admin(current_user, db)
    policy = nc_tax_policy_version(
        country_code="IN", jurisdiction_code="national", tax_year=request.tax_year, tax_regime=request.tax_regime, version=request.version,
        effective_from=request.effective_from, effective_to=request.effective_to,
        rules=request.rules.model_dump(mode="json"), lifecycle_status="draft", created_by=admin.user_id,
    )
    try:
        db.add(policy)
        db.flush()
        record_payroll_event(db, actor_user_id=admin.user_id, action="tax_policy_created", details={"tax_year": request.tax_year, "tax_regime": request.tax_regime, "version": request.version})
        db.commit()
        db.refresh(policy)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A tax policy already exists for that year and version")
    except SQLAlchemyError:
        db.rollback()
        raise
    return {"status": "success", "message": "Tax policy saved as draft", "tax_policy_code": str(policy.tax_policy_code)}


@router.post("/activateTaxPolicy")
def activate_tax_policy(
    request: ActivateTaxPolicyRequest, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)
):
    """Approve a draft policy, optionally replacing the active version atomically."""
    admin = require_active_payroll_admin(current_user, db)
    policy = db.query(nc_tax_policy_version).filter(nc_tax_policy_version.tax_policy_code == request.tax_policy_code).with_for_update().first()
    if not policy:
        raise HTTPException(status_code=404, detail="Tax policy not found")
    if policy.lifecycle_status != "draft":
        raise HTTPException(status_code=409, detail="Only draft tax policies can be activated")
    active = db.query(nc_tax_policy_version).filter(
        nc_tax_policy_version.country_code == policy.country_code,
        nc_tax_policy_version.jurisdiction_code == policy.jurisdiction_code,
        nc_tax_policy_version.tax_year == policy.tax_year,
        nc_tax_policy_version.tax_regime == policy.tax_regime,
        nc_tax_policy_version.lifecycle_status == "active",
    ).with_for_update().first()
    if active and not request.replace_active_policy:
        raise HTTPException(
            status_code=409,
            detail="An active policy already exists for this tax year and regime; set replace_active_policy to true to retire it and activate this draft",
        )
    replaced_policy_code = None
    if active:
        active.lifecycle_status = "retired"
        replaced_policy_code = str(active.tax_policy_code)
    policy.lifecycle_status = "active"
    policy.approved_by = admin.user_id
    policy.approved_at = datetime.now(timezone.utc)
    try:
        created_drafts, skipped_drafts = create_policy_activation_drafts(
            db, policy=policy, actor_user_id=admin.user_id
        )
        if active:
            record_payroll_event(
                db,
                actor_user_id=admin.user_id,
                action="tax_policy_retired",
                details={
                    "tax_year": active.tax_year,
                    "tax_policy_code": str(active.tax_policy_code),
                    "replacement_tax_policy_code": str(policy.tax_policy_code),
                },
            )
        record_payroll_event(
            db,
            actor_user_id=admin.user_id,
            action="tax_policy_activated",
            details={
                "tax_year": policy.tax_year,
                "tax_policy_code": str(policy.tax_policy_code),
                "replaced_tax_policy_code": replaced_policy_code,
                "automatic_draft_count": created_drafts,
                "skipped_employee_count": skipped_drafts,
            },
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return {
        "status": "success",
        "message": "Tax policy replaced and activated; new annual tax drafts were created where salary data is complete" if active else "Tax policy activated; initial annual tax drafts were created where salary data is complete",
        "tax_policy_code": str(policy.tax_policy_code),
        "replaced_tax_policy_code": replaced_policy_code,
        "automatic_draft_count": created_drafts,
        "skipped_employee_count": skipped_drafts,
    }


@router.post("/saveEmployeeTaxProfile")
def save_employee_tax_profile(
    request: SaveEmployeeTaxProfileRequest, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)
):
    """Save employment dates and create a salary-only annual tax draft."""
    admin = require_active_payroll_admin(current_user, db)
    _employee(db, request.employee_user_id)
    profile = db.query(nc_employee_tax_profile).filter(
        nc_employee_tax_profile.employee_user_id == request.employee_user_id,
        nc_employee_tax_profile.tax_year == request.tax_year,
    ).with_for_update().first()
    if profile is None:
        profile = nc_employee_tax_profile(
            employee_user_id=request.employee_user_id, tax_year=request.tax_year, tax_regime=request.tax_regime,
            residency_status="resident", employment_start_date=request.employment_start_date,
            employment_end_date=request.employment_end_date, other_income=0,
            previous_employer_taxable_income=0, previous_employer_tds=0, declarations={},
            approved_declarations={}, lifecycle_status="approved", approved_by=admin.user_id,
            approved_at=datetime.now(timezone.utc), created_by=admin.user_id,
        )
        db.add(profile)
    else:
        # This V1 calculation is intentionally salary-only.  Clear values
        # left by earlier experimental versions so they cannot be mistaken for
        # supported inputs.
        profile.tax_regime = request.tax_regime
        profile.residency_status = "resident"
        profile.other_income = 0
        profile.previous_employer_taxable_income = 0
        profile.previous_employer_tds = 0
        profile.declarations = {}
        profile.approved_declarations = {}
        profile.employment_start_date = request.employment_start_date
        profile.employment_end_date = request.employment_end_date
        profile.lifecycle_status = "approved"
        profile.approved_by = admin.user_id
        profile.approved_at = datetime.now(timezone.utc)
        profile.updated_by = admin.user_id
        profile.updated_at = datetime.now(timezone.utc)
    try:
        db.flush()
        record_payroll_event(db, actor_user_id=admin.user_id, action="employee_tax_profile_saved", employee_user_id=request.employee_user_id, details={"tax_year": request.tax_year, "tax_regime": request.tax_regime})
        employee = _employee(db, request.employee_user_id)
        draft = create_salary_only_tax_draft(
            db,
            employee=employee,
            tax_year=request.tax_year,
            as_of_period=(request.employment_start_date.strftime("%Y-%m") if request.employment_start_date else f"{request.tax_year[:4]}-04"),
            actor_user_id=admin.user_id,
            trigger="employment_dates_updated",
        )
        db.commit()
        db.refresh(profile)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Concurrent profile update; please retry")
    except SQLAlchemyError:
        db.rollback()
        raise
    return {"status": "success", "message": "Employee tax profile saved; annual tax draft created" if draft else "Employee tax profile saved; annual tax draft will be created after salary setup and an active tax policy are available", "tax_profile_code": str(profile.tax_profile_code), "tax_computation_code": str(draft.tax_computation_code) if draft else None}


@router.post("/calculateAnnualTax", response_model=TaxComputationResponse, status_code=status.HTTP_201_CREATED)
def calculate_annual_tax(
    request: CalculateAnnualTaxRequest, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)
):
    """Build a new draft using final past payslips and future effective salary versions."""
    admin = require_active_payroll_admin(current_user, db)
    employee = _employee(db, request.employee_user_id)
    profile = db.query(nc_employee_tax_profile).filter(
        nc_employee_tax_profile.employee_user_id == request.employee_user_id,
        nc_employee_tax_profile.tax_year == request.tax_year, nc_employee_tax_profile.lifecycle_status == "approved",
    ).first()
    if not profile:
        raise HTTPException(status_code=409, detail="An approved employee tax profile is required before calculation")
    policy = active_tax_policy(db, request.tax_year, profile.tax_regime)
    if not policy:
        raise HTTPException(
            status_code=409,
            detail=f"An active {profile.tax_regime.title()} Regime tax policy is required before calculation",
        )
    try:
        computation = create_salary_only_tax_draft(
            db, employee=employee, tax_year=request.tax_year, as_of_period=request.as_of_period,
            actor_user_id=admin.user_id, trigger="manual",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    try:
        db.commit()
        db.refresh(computation)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Concurrent tax calculation; please retry")
    except SQLAlchemyError:
        db.rollback()
        raise
    return TaxComputationResponse(status="success", message="Annual tax computation created as draft", computation=_item(computation))


@router.post("/reviewAnnualTax", response_model=TaxComputationResponse)
def review_annual_tax(request: TaxComputationActionRequest, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    admin = require_active_payroll_admin(current_user, db)
    computation = db.query(nc_annual_tax_computation).filter(nc_annual_tax_computation.tax_computation_code == request.tax_computation_code).with_for_update().first()
    if not computation:
        raise HTTPException(status_code=404, detail="Annual tax computation not found")
    if computation.lifecycle_status != "draft":
        raise HTTPException(status_code=409, detail="Only draft annual tax computations can be reviewed")
    computation.lifecycle_status = "reviewed"
    try:
        record_payroll_event(db, actor_user_id=admin.user_id, action="annual_tax_reviewed", employee_user_id=computation.employee_user_id, details={"tax_computation_code": str(computation.tax_computation_code)})
        db.commit(); db.refresh(computation)
    except SQLAlchemyError:
        db.rollback(); raise
    return TaxComputationResponse(status="success", message="Annual tax computation reviewed", computation=_item(computation))


@router.post("/publishAnnualTax", response_model=TaxComputationResponse)
def publish_annual_tax(request: TaxComputationActionRequest, background_tasks: BackgroundTasks, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    admin = require_active_payroll_admin(current_user, db)
    computation = db.query(nc_annual_tax_computation).filter(nc_annual_tax_computation.tax_computation_code == request.tax_computation_code).with_for_update().first()
    if not computation:
        raise HTTPException(status_code=404, detail="Annual tax computation not found")
    if computation.lifecycle_status != "reviewed":
        raise HTTPException(status_code=409, detail="Only reviewed annual tax computations can be published")
    computation.lifecycle_status = "published"; computation.published_by = admin.user_id; computation.published_at = datetime.now(timezone.utc)
    generated_path = None
    try:
        employee_user = db.get(nc_user, computation.employee_user_id)
        employee_name = " ".join(filter(None, (employee_user.firstName, employee_user.lastName))) if employee_user else "Employee"
        generated_path = generate_tax_statement_pdf(computation=computation, employee_name=employee_name)
        computation.statement_file_path = generated_path
        notification = queue_annual_tax_published_notification(db, computation, admin.user_id)
        db.flush()
        notification_code = str(notification.notification_code)
        record_payroll_event(db, actor_user_id=admin.user_id, action="annual_tax_published", employee_user_id=computation.employee_user_id, details={"tax_computation_code": str(computation.tax_computation_code)})
        db.commit(); db.refresh(computation)
    except Exception:
        db.rollback()
        delete_generated_tax_statement(generated_path)
        raise
    background_tasks.add_task(deliver_notification_emails, [notification_code])
    return TaxComputationResponse(status="success", message="Annual tax computation published", computation=_item(computation))


@router.get("/getMyAnnualTax", response_model=TaxComputationListResponse)
def get_my_annual_tax(tax_year: str = Query(..., pattern=r"^\d{4}-\d{2}$"), current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """Employees can see only their own published annual computation history."""
    security.get_request_user(current_user, db)
    computations = db.query(nc_annual_tax_computation).filter(
        nc_annual_tax_computation.employee_user_id == current_user["member_id"], nc_annual_tax_computation.tax_year == tax_year,
        nc_annual_tax_computation.lifecycle_status == "published",
    ).order_by(nc_annual_tax_computation.version.desc()).all()
    return TaxComputationListResponse(status="success", message="Published annual tax computations fetched", total=len(computations), computations=[_item(item) for item in computations])


@router.get("/downloadMyAnnualTaxStatement")
def download_my_annual_tax_statement(tax_computation_code: UUID = Query(...), current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """Download only the signed-in employee's own published tax statement."""
    security.get_request_user(current_user, db)
    computation = db.query(nc_annual_tax_computation).filter(
        nc_annual_tax_computation.tax_computation_code == tax_computation_code,
        nc_annual_tax_computation.employee_user_id == current_user["member_id"],
        nc_annual_tax_computation.lifecycle_status == "published",
    ).first()
    if not computation:
        raise HTTPException(status_code=404, detail="Annual tax statement not found")
    return private_pdf_response(_statement_file(computation), filename=f"annual-tax-{computation.tax_year}.pdf")


@router.get("/downloadAnnualTaxStatement")
def download_annual_tax_statement(tax_computation_code: UUID = Query(...), current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """Allow Payroll Admin to download a published employee tax statement."""
    require_active_payroll_admin(current_user, db)
    computation = db.query(nc_annual_tax_computation).filter(
        nc_annual_tax_computation.tax_computation_code == tax_computation_code,
        nc_annual_tax_computation.lifecycle_status == "published",
    ).first()
    if not computation:
        raise HTTPException(status_code=404, detail="Annual tax statement not found")
    return private_pdf_response(_statement_file(computation), filename=f"annual-tax-{computation.tax_year}.pdf")
