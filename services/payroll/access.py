"""Shared authorization guards for payroll routes."""

from fastapi import HTTPException

import security


def require_active_payroll_admin(current_user: dict, db):
    """Return an active Payroll Admin or reject the request consistently."""
    payroll_admin = security.require_roles(
        current_user,
        db,
        (security.PAYROLL_ADMIN_ACCESS_LEVEL,),
    )
    if payroll_admin.status != 1 or payroll_admin.deleted:
        raise HTTPException(status_code=403, detail="Inactive Payroll Admin cannot access payroll")
    return payroll_admin
