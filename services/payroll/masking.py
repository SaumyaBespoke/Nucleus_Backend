"""Salary masking for payslip responses.

Payslip amounts are masked by default. Real figures are returned only:

* in the PDF the owner downloads (every role);
* in the owner's own detail view only when the owner is a Payroll Admin or
  Super Admin. Employees, Managers and HR Admins never get figures on screen:
  their detail view is masked too and they use Download; and
* to an active Payroll Admin or Super Admin reviewing an unpublished payslip
  (draft, reviewed or rejected) in the approval queue.

Every other response that carries a payslip amount uses ``MASKED_AMOUNT``.
The masking is applied by the backend, so a client cannot opt out of it.
"""

from __future__ import annotations

MASKED_AMOUNT = "******"

# Payslip states an admin may still open with real figures in the review queue.
UNPUBLISHED_REVIEW_STATES = frozenset({"draft", "reviewed", "rejected"})

PAYSLIP_AMOUNT_FIELDS = ("gross_earnings", "total_deductions", "net_pay")


def mask_amount(value):
    """Return the masked placeholder for a present amount, ``None`` otherwise."""
    return None if value is None else MASKED_AMOUNT


def mask_payslip_summary(summary: dict) -> dict:
    """Return a copy of a payslip summary with every amount masked."""
    masked = dict(summary)
    for field in PAYSLIP_AMOUNT_FIELDS:
        if field in masked:
            masked[field] = mask_amount(masked[field])
    masked["amounts_masked"] = True
    return masked


def admin_may_view_amounts(payslip) -> bool:
    """Whether an admin reviewer may see real figures for this payslip.

    Only unpublished payslips qualify. A published payslip belongs to the
    employee alone.
    """
    return getattr(payslip, "lifecycle_status", None) in UNPUBLISHED_REVIEW_STATES


def may_view_own_amounts_on_screen(user) -> bool:
    """Whether the payslip owner may see their own figures outside the PDF.

    Only Payroll Admins and Super Admins. Everyone else downloads the PDF.
    """
    import security

    return getattr(user, "accessLevel", None) in (
        security.PAYROLL_ADMIN_ACCESS_LEVEL,
        security.ORGANIZATION_ADMIN,
    )


def mask_payslip_detail(detail: dict) -> dict:
    """Return a copy of a payslip detail with summary and line amounts masked."""
    masked = mask_payslip_summary(detail)
    for key in ("earnings", "deductions"):
        if key in masked:
            masked[key] = [
                {**line, "amount": mask_amount(line.get("amount"))} for line in masked[key]
            ]
    return masked
