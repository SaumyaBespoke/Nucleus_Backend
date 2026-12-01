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


# Super Admin may run the monthly payslip workflow (create run, generate,
# approve / send back, publish). Salary structures, tax and payslip
# corrections stay with Payroll Admin through require_active_payroll_admin.
PAYSLIP_WORKFLOW_LEVELS = (security.PAYROLL_ADMIN_ACCESS_LEVEL, security.ORGANIZATION_ADMIN)


def require_payslip_workflow_operator(current_user: dict, db):
    """Return an active Payroll Admin or Super Admin for payslip workflow routes."""
    operator = security.require_roles(current_user, db, PAYSLIP_WORKFLOW_LEVELS)
    if operator.status != 1 or operator.deleted:
        raise HTTPException(status_code=403, detail="Inactive account cannot run the payslip workflow")
    return operator
