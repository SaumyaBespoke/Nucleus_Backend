"""Write payroll audit events in the caller's existing database transaction."""

from models.payroll.audit import nc_payroll_audit_event


def record_payroll_event(
    db,
    *,
    actor_user_id,
    action: str,
    payroll_run_code=None,
    payslip_code=None,
    employee_user_id=None,
    details: dict | None = None,
) -> None:
    db.add(nc_payroll_audit_event(
        actor_user_id=actor_user_id,
        action=action,
        payroll_run_code=payroll_run_code,
        payslip_code=payslip_code,
        employee_user_id=employee_user_id,
        details=details or {},
    ))
