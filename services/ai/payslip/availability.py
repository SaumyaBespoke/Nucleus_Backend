"""Expose the employee's own payslip availability to the assistant."""

from datetime import date
from typing import Annotated, Literal

from fastapi import HTTPException
from langchain_core.tools import tool
from pydantic import StringConstraints

import security
from services.ai.payslip.actions import PayslipAction, record_payslip_action
from services.payroll.own_payslips import list_own_published_payslips, resolve_own_published_payslip
from services.payroll.payslip_documents import payslip_view_url, stored_ref_from_payslip
from services.payroll.storage import PayslipDocumentStorageError, get_payslip_document_store


PayPeriod = Annotated[str, StringConstraints(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]

# The exact sentences the assistant uses when there is nothing to download (QA 07-Dec).
NONE_AT_ALL = "No payslip is available for you yet."


def month_name(period: str | None) -> str:
    """'2026-11' -> 'November 2026'."""
    try:
        year, month = (int(part) for part in str(period).split("-"))
        return date(year, month, 1).strftime("%B %Y")
    except (TypeError, ValueError):
        return str(period or "")


def not_available(period: str | None) -> str:
    return f"No payslip is available for {month_name(period)}." if period else NONE_AT_ALL


def payslip_tools(current_user: dict, db) -> list:
    employee_id = security.get_request_user(current_user, db).user_id

    @tool
    def list_my_payslips() -> dict:
        """List the months for which the signed-in user has a payslip. Use it when the user asks for
        'my payslip' without a month, or asks which payslips they have."""
        page = list_own_published_payslips(db, employee_id, limit=24)
        months = [row["pay_period"] for row in page["payslips"] if row["has_document"]]
        if not months:
            return {"available_months": [], "message": NONE_AT_ALL}
        return {"available_months": [month_name(m) for m in months], "latest": month_name(months[0])}

    @tool
    def check_my_payslip(pay_period: PayPeriod | Literal["latest"]) -> dict:
        """Check availability of the signed-in user's own payslip for YYYY-MM or explicitly requested latest.
        When it is available the chat shows a Download payslip button."""
        period = None if pay_period == "latest" else pay_period
        try:
            row = resolve_own_published_payslip(db, employee_id, pay_period=period)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return {"pay_period": period, "available": False, "message": not_available(period)}

        try:
            ref = stored_ref_from_payslip(row)
            available = bool(ref and get_payslip_document_store(provider=ref.provider).exists(ref))
        except PayslipDocumentStorageError:
            return {
                "pay_period": row.pay_period,
                "available": False,
                "storage_unavailable": True,
                "message": "The payslip file could not be reached right now. Please try again in a few minutes.",
            }
        if available:
            record_payslip_action(
                PayslipAction("download_payslip", row.payslip_code, row.pay_period, True, payslip_view_url(row))
            )
            return {"pay_period": row.pay_period, "month": month_name(row.pay_period), "available": True}
        return {"pay_period": row.pay_period, "available": False, "message": not_available(row.pay_period)}

    return [list_my_payslips, check_my_payslip]
