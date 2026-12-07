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
