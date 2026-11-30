"""Salary masking for payslip responses.

Payslip amounts are masked by default. Real figures are returned only:

* to the employee who owns the payslip, in their own detail view and in the
  PDF they download; and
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
