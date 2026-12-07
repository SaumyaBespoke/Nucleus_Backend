"""Expose the employee's own payslip availability to the assistant."""

from typing import Annotated, Literal

from fastapi import HTTPException
from langchain_core.tools import tool
from pydantic import StringConstraints

import security
from services.ai.payslip.actions import PayslipAction, record_payslip_action
from services.payroll.own_payslips import resolve_own_published_payslip
from services.payroll.payslip_documents import stored_ref_from_payslip
from services.payroll.storage import PayslipDocumentStorageError, get_payslip_document_store


PayPeriod = Annotated[str, StringConstraints(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]


def payslip_tools(current_user: dict, db) -> list:
    employee_id = security.get_request_user(current_user, db).user_id

    @tool
    def check_my_payslip(pay_period: PayPeriod | Literal["latest"]) -> dict:
        """Check availability of the signed-in user's own payslip for YYYY-MM or explicitly requested latest."""
        period = None if pay_period == "latest" else pay_period
        try:
            row = resolve_own_published_payslip(db, employee_id, pay_period=period)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return {"pay_period": period, "available": False}

        try:
            ref = stored_ref_from_payslip(row)
            available = bool(ref and get_payslip_document_store(provider=ref.provider).exists(ref))
        except PayslipDocumentStorageError:
            return {"pay_period": row.pay_period, "available": False, "storage_unavailable": True}
        if available:
            record_payslip_action(PayslipAction("view_payslip", row.payslip_code, row.pay_period, True))
        return {"pay_period": row.pay_period, "available": available}

    return [check_my_payslip]
