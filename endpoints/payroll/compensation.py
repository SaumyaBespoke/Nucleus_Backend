from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

import security
from database import get_db
from models.compensationDetails import nc_CompensationDetails
from models.employeeDetails import nc_EmployeeDetails
from models.payroll.tax import nc_employee_tax_profile
from services.payroll.audit import record_payroll_event
from services.payroll.tax_calculation import tax_year_for_period
from services.payroll.tax_workflow import create_salary_only_tax_draft
from services.payroll.access import require_active_payroll_admin
from schemas.payroll.compensation import (
    CompensationVersionItem,
    CompensationHistoryResponse,
    CreateCompensationVersionRequest,
    CreateCompensationVersionResponse,
)


router = APIRouter()


def _validate_effective_date_for_salary_version(db: Session, *, employee_user_id, effective_from: date, has_existing_version: bool):
    """Allow a real joining date only for an employee's first salary version.

    Later changes remain month-start revisions.  This prevents an accidental
    mid-month raise from silently creating a split-salary calculation that the
    product has not approved.
    """
    if effective_from.day == 1:
        return
    if has_existing_version:
        raise HTTPException(
            status_code=422,
            detail="Later salary revisions must be effective from the first day of a payroll month",
        )
    tax_year = tax_year_for_period(effective_from.strftime("%Y-%m"))
    profile = db.query(nc_employee_tax_profile.tax_profile_code).filter(
        nc_employee_tax_profile.employee_user_id == employee_user_id,
        nc_employee_tax_profile.tax_year == tax_year,
        nc_employee_tax_profile.lifecycle_status == "approved",
        nc_employee_tax_profile.employment_start_date == effective_from,
    ).first()
    if not profile:
        raise HTTPException(
            status_code=422,
            detail=(
                "A first salary version with a mid-month effective date requires an approved "
                "employee tax profile with the same employment_start_date"
            ),
        )


def _compensation_item(compensation: nc_CompensationDetails, employee_user_id) -> CompensationVersionItem:
    return CompensationVersionItem(
        compensation_code=str(compensation.tid),
        employee_user_id=str(employee_user_id),
        effective_from=compensation.effective_from,
        effective_to=compensation.effective_to,
        annual_ctc=compensation.annual_ctc,
        currency_code=compensation.currency_code,
        basic_salary=compensation.basic_salary,
        hra=compensation.hra,
        special_allowance=compensation.special_allowance,
        bonus=compensation.bonus or Decimal("0"),
        pf_applicable=compensation.pf_applicable,
        employee_pf=compensation.pf or Decimal("0"),
        employer_pf=compensation.employer_pf or Decimal("0"),
        professional_tax_state=compensation.professional_tax_state,
        professional_tax=compensation.professional_tax or Decimal("0"),
        salary_revision_reason=compensation.salary_revision_reason,
    )


@router.post(
    "/createCompensationVersion",
    response_model=CreateCompensationVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
def createCompensationVersion(
    compensation_request: CreateCompensationVersionRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Create a future/current compensation version without overwriting salary history."""
    payroll_admin = require_active_payroll_admin(current_user, db)

    employee = (
        db.query(nc_EmployeeDetails)
        .filter(
            nc_EmployeeDetails.user_id == compensation_request.employee_user_id,
            or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None)),
        )
        .first()
    )
    if not employee:
        raise HTTPException(status_code=404, detail="Active employee details not found")

    legacy_compensation = (
        db.query(nc_CompensationDetails)
        .filter(
            nc_CompensationDetails.job_code == employee.job_code,
            or_(nc_CompensationDetails.deleted.is_(False), nc_CompensationDetails.deleted.is_(None)),
            nc_CompensationDetails.effective_from.is_(None),
        )
        .first()
    )
    if not compensation_request.pf_applicable and (
        compensation_request.employee_pf != 0 or compensation_request.employer_pf != 0
    ):
        raise HTTPException(
            status_code=422,
            detail="Employee and employer PF amounts must be zero when PF is not applicable",
        )
    if compensation_request.professional_tax > 0 and not compensation_request.professional_tax_state:
        raise HTTPException(status_code=422, detail="Professional tax state is required when Professional Tax is greater than zero")

    # Legacy rows predate effective salary versions. The first Payroll Admin
    # save adopts that row as the initial version instead of forcing manual SQL.
    if legacy_compensation:
        _validate_effective_date_for_salary_version(
            db,
            employee_user_id=employee.user_id,
            effective_from=compensation_request.effective_from,
            has_existing_version=False,
        )
        compensation = legacy_compensation
        compensation.status = 1
        compensation.deleted = False
        compensation.basic_salary = compensation_request.basic_salary
        compensation.hra = compensation_request.hra
        compensation.special_allowance = compensation_request.special_allowance
        compensation.bonus = compensation_request.bonus
        compensation.pf = compensation_request.employee_pf
        compensation.employer_pf = compensation_request.employer_pf
        compensation.professional_tax = compensation_request.professional_tax
        # TDS is intentionally not a salary-setup input. It is calculated
        # from a published annual tax computation when the policy is active.
        compensation.tds = Decimal("0")
        compensation.effective_from = compensation_request.effective_from
        compensation.effective_to = None
        compensation.annual_ctc = compensation_request.annual_ctc
        compensation.currency_code = compensation_request.currency_code
        compensation.pf_applicable = compensation_request.pf_applicable
        compensation.professional_tax_state = (
            compensation_request.professional_tax_state.strip()
            if compensation_request.professional_tax_state
            else None
        )
        compensation.salary_revision_reason = (
            compensation_request.salary_revision_reason.strip()
            if compensation_request.salary_revision_reason
            else "Initial effective-dated salary setup"
        )
        compensation.updated_by = payroll_admin.user_id
        compensation.update_time = datetime.now(timezone.utc)
        try:
            automatic_tax_draft = create_salary_only_tax_draft(
                db,
                employee=employee,
                tax_year=tax_year_for_period(compensation_request.effective_from.strftime("%Y-%m")),
                as_of_period=compensation_request.effective_from.strftime("%Y-%m"),
                actor_user_id=payroll_admin.user_id,
                trigger="salary_updated",
            )
            record_payroll_event(
                db,
                actor_user_id=payroll_admin.user_id,
                action="legacy_compensation_adopted",
                employee_user_id=employee.user_id,
                details={"effective_from": compensation_request.effective_from.isoformat()},
            )
            db.commit()
            db.refresh(compensation)
        except SQLAlchemyError:
            db.rollback()
            raise
        return CreateCompensationVersionResponse(
            status="success",
            message=("Legacy compensation adopted; annual tax draft created for review" if automatic_tax_draft else "Legacy compensation adopted as the initial effective salary version"),
            compensation=_compensation_item(compensation, employee.user_id),
        )

    latest_compensation = (
        db.query(nc_CompensationDetails)
        .filter(
            nc_CompensationDetails.job_code == employee.job_code,
            or_(nc_CompensationDetails.deleted.is_(False), nc_CompensationDetails.deleted.is_(None)),
        )
        .order_by(nc_CompensationDetails.effective_from.desc())
        .with_for_update()
        .first()
    )
    _validate_effective_date_for_salary_version(
        db,
        employee_user_id=employee.user_id,
        effective_from=compensation_request.effective_from,
        has_existing_version=latest_compensation is not None,
    )
    if latest_compensation and compensation_request.effective_from <= latest_compensation.effective_from:
        raise HTTPException(
            status_code=409,
            detail="New compensation must start after the latest compensation version",
        )

    if latest_compensation and (
        latest_compensation.effective_to is None
        or latest_compensation.effective_to >= compensation_request.effective_from
    ):
        latest_compensation.effective_to = compensation_request.effective_from - timedelta(days=1)
        latest_compensation.updated_by = payroll_admin.user_id
        latest_compensation.update_time = datetime.now(timezone.utc)

    compensation = nc_CompensationDetails(
        job_code=employee.job_code,
        status=1,
        basic_salary=compensation_request.basic_salary,
        hra=compensation_request.hra,
        special_allowance=compensation_request.special_allowance,
        bonus=compensation_request.bonus,
        pf=compensation_request.employee_pf,
        employer_pf=compensation_request.employer_pf,
        professional_tax=compensation_request.professional_tax,
        # Legacy column retained for old records; new salary versions never
        # accept a manually configured TDS value.
        tds=Decimal("0"),
        effective_from=compensation_request.effective_from,
        annual_ctc=compensation_request.annual_ctc,
        currency_code=compensation_request.currency_code,
        pf_applicable=compensation_request.pf_applicable,
        professional_tax_state=(
            compensation_request.professional_tax_state.strip()
            if compensation_request.professional_tax_state
            else None
        ),
        salary_revision_reason=(
            compensation_request.salary_revision_reason.strip()
            if compensation_request.salary_revision_reason
            else None
        ),
        created_by=payroll_admin.user_id,
    )
    try:
        db.add(compensation)
        db.flush()
        automatic_tax_draft = create_salary_only_tax_draft(
            db,
            employee=employee,
            tax_year=tax_year_for_period(compensation_request.effective_from.strftime("%Y-%m")),
            as_of_period=compensation_request.effective_from.strftime("%Y-%m"),
            actor_user_id=payroll_admin.user_id,
            trigger="salary_updated",
        )
        record_payroll_event(
            db,
            actor_user_id=payroll_admin.user_id,
            action="compensation_version_created",
            employee_user_id=employee.user_id,
            details={"effective_from": compensation_request.effective_from.isoformat()},
        )
        db.commit()
        db.refresh(compensation)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A compensation version already exists for this start date")
    except SQLAlchemyError:
        db.rollback()
        raise

    return CreateCompensationVersionResponse(
        status="success",
        message=("Compensation version created; annual tax draft created for review" if automatic_tax_draft else "Compensation version created successfully"),
        compensation=_compensation_item(compensation, employee.user_id),
    )


@router.get("/getActiveCompensation", response_model=CompensationVersionItem)
def getActiveCompensation(
    employee_user_id: UUID = Query(..., description="Employee user ID"),
    as_of: date = Query(..., description="Date to resolve in YYYY-MM-DD format"),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Return the compensation version active for one employee on one date."""
    require_active_payroll_admin(current_user, db)

    employee = (
        db.query(nc_EmployeeDetails)
        .filter(
            nc_EmployeeDetails.user_id == employee_user_id,
            or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None)),
        )
        .first()
    )
    if not employee:
        raise HTTPException(status_code=404, detail="Active employee details not found")

    compensation = (
        db.query(nc_CompensationDetails)
        .filter(
            nc_CompensationDetails.job_code == employee.job_code,
            or_(nc_CompensationDetails.deleted.is_(False), nc_CompensationDetails.deleted.is_(None)),
            nc_CompensationDetails.effective_from <= as_of,
            or_(
                nc_CompensationDetails.effective_to.is_(None),
                nc_CompensationDetails.effective_to >= as_of,
            ),
        )
        .order_by(nc_CompensationDetails.effective_from.desc())
        .first()
    )
    if not compensation:
        raise HTTPException(status_code=404, detail="No active compensation version found for this date")

    return _compensation_item(compensation, employee.user_id)


@router.get("/getCompensationHistory", response_model=CompensationHistoryResponse)
def getCompensationHistory(
    employee_user_id: UUID = Query(..., description="Employee user ID"),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    offset: int = Query(default=0, ge=0, description="Number of salary versions to skip"),
    limit: int = Query(default=20, ge=1, le=100, description="Maximum salary versions to return"),
):
    """Return an employee's effective-dated compensation history for Payroll Admin."""
    require_active_payroll_admin(current_user, db)

    employee = (
        db.query(nc_EmployeeDetails)
        .filter(
            nc_EmployeeDetails.user_id == employee_user_id,
            or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None)),
        )
        .first()
    )
    if not employee:
        raise HTTPException(status_code=404, detail="Active employee details not found")

    query = (
        db.query(nc_CompensationDetails)
        .filter(
            nc_CompensationDetails.job_code == employee.job_code,
            or_(nc_CompensationDetails.deleted.is_(False), nc_CompensationDetails.deleted.is_(None)),
            nc_CompensationDetails.effective_from.isnot(None),
        )
    )
    total = query.count()
    compensation_versions = (
        query.order_by(nc_CompensationDetails.effective_from.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return CompensationHistoryResponse(
        status="success",
        message="Compensation history fetched successfully",
        employee_user_id=str(employee.user_id),
        total=total,
        offset=offset,
        limit=limit,
        compensation_versions=[
            _compensation_item(compensation, employee.user_id)
            for compensation in compensation_versions
        ],
    )
