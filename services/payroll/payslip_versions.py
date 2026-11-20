"""Reusable latest-version rules for immutable payslip records."""

from sqlalchemy import exists
from sqlalchemy.orm import aliased

from models.payroll.payslips import nc_payslip


def latest_payslip_version_filter(*, published_only: bool = False):
    """Return a predicate that keeps only the latest version for each employee/month."""
    newer_version = aliased(nc_payslip)
    conditions = [
        newer_version.job_code == nc_payslip.job_code,
        newer_version.pay_period == nc_payslip.pay_period,
        newer_version.version > nc_payslip.version,
    ]
    if published_only:
        conditions.append(newer_version.lifecycle_status == "published")
    return ~exists().where(*conditions)


def has_newer_payslip_version(db, payslip) -> bool:
    """Return whether a newer immutable replacement already supersedes a payslip."""
    return db.query(nc_payslip.payslip_code).filter(
        nc_payslip.job_code == payslip.job_code,
        nc_payslip.pay_period == payslip.pay_period,
        nc_payslip.version > payslip.version,
    ).first() is not None


def current_run_payslips_query(db, payroll_run_code, *, lock: bool = False):
    """Return current payslip versions for one monthly payroll run."""
    query = db.query(nc_payslip).filter(
        nc_payslip.payroll_run_code == payroll_run_code,
        latest_payslip_version_filter(),
    )
    return query.with_for_update() if lock else query
