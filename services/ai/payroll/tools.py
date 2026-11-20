"""Payroll tools, including the existing Payslip intent tools.

Payslip view and download record intent only. They do not open a file.
Payroll publication prepares a confirmation and does not write during the proposal.
"""

from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

import security
from endpoints.payroll.admin_payslip_queue import getAdminPayslips
from endpoints.payroll.employee_payslips import getPayslip
from endpoints.payroll.notifications import getNotifications
from endpoints.payroll.runs import getPayrollRunSummary, getPayrollRuns
from endpoints.payroll.tax import get_my_annual_tax
from models.payroll.payslips import nc_payslip
from models.payroll.runs import nc_payroll_run
from services.ai.confirmation import propose_confirmation, require_conversation_id
from services.ai.errors import tool_result
from services.ai.payroll.mutations import PUBLISH_PAYROLL_RUN
from services.payroll.payslip_versions import latest_payslip_version_filter
from services.ai.payslip.chat import DOWNLOAD_SIGNAL, VIEW_SIGNAL, download_payslip, view_payslip
from services.payroll.access import require_active_payroll_admin
from services.payroll.workflow import payroll_run_completeness


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PayslipListArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pay_period: Optional[str] = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


class TaxArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tax_year: str = Field(pattern=r"^\d{4}-\d{2}$")


class RunListArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lifecycle_status: Optional[str] = Field(
        default=None,
        pattern=r"^(preparing|partially_published|published)$",
    )


class PayrollRunSummaryArguments(BaseModel):
    """One payroll run. The signed-in admin is not accepted here."""

    model_config = ConfigDict(extra="forbid")

    payroll_run_code: UUID


class PayrollRunCompletenessArguments(BaseModel):
    """Completeness page for one payroll run. Actor identity is not accepted."""

    model_config = ConfigDict(extra="forbid")

    payroll_run_code: UUID
    missing_basis: str = Field(default="linked", pattern=r"^(linked|published)$")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


class PublishPayrollRunArguments(BaseModel):
    """One payroll run to publish. Actor identity is not accepted."""

    model_config = ConfigDict(extra="forbid")

    payroll_run_code: UUID


class AdminPayslipQueueArguments(BaseModel):
    """Payslip queue page for one payroll run. Actor identity is not accepted."""

    model_config = ConfigDict(extra="forbid")

    payroll_run_code: UUID
    lifecycle_status: Optional[str] = Field(
        default=None,
        pattern=r"^(draft|reviewed|rejected|published)$",
    )
    include_history: bool = False
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


PAYROLL_UNAVAILABLE = "The payroll information could not be read."
_QUEUE_PAGE_LIMIT = 100


def _allow(row, names: tuple[str, ...]) -> dict:
    """Copy only the named fields. Every name is required.

    A missing mapping key or attribute fails the read. Extra mapping keys and
    attributes are dropped. Page coordinates are optional and are handled by
    the caller, because a tax list has no offset or limit.
    """
    if isinstance(row, dict):
        return {name: row[name] for name in names}
    return {name: getattr(row, name) for name in names}


def _record_list(result, collection: str, item_fields: tuple[str, ...]) -> dict:
    """Project one paged response. Transport status text is not included."""
    page_fields = ("total", "offset", "limit")
    if isinstance(result, dict):
        view = {name: result[name] for name in page_fields if name in result}
        rows = result.get(collection, [])
    else:
        view = {name: getattr(result, name) for name in page_fields if hasattr(result, name)}
        rows = getattr(result, collection)
    view[collection] = [_allow(row, item_fields) for row in rows]
    return view


_PAYSLIP_FIELDS = (
    "payslip_code",
    "pay_period",
    "payslip_name",
    "version",
    "published_at",
)
_TAX_FIELDS = (
    "tax_computation_code",
    "employee_user_id",
    "tax_year",
    "version",
    "projected_annual_income",
    "taxable_income",
    "projected_annual_tax",
    "tds_deducted_ytd",
    "remaining_tds",
    "recommended_monthly_tds",
    "lifecycle_status",
    "created_at",
    "published_at",
)
_PAYROLL_NOTIFICATION_FIELDS = (
    "notification_code",
    "notification_type",
    "title",
    "body",
    "resource_code",
    "delivery_status",
    "email_delivery_status",
    "email_sent_at",
    "created_at",
    "read_at",
)
_PAYROLL_RUN_FIELDS = (
    "payroll_run_code",
    "pay_period",
    "lifecycle_status",
    "created_at",
    "published_at",
)


def _payroll_run(db, payroll_run_code: UUID):
    """Load the run the completeness service requires."""
    payroll_run = (
        db.query(nc_payroll_run)
        .filter(nc_payroll_run.payroll_run_code == payroll_run_code)
        .first()
    )
    if payroll_run is None:
        raise HTTPException(status_code=404, detail="Payroll run not found")
    return payroll_run


def _summary_view(result) -> dict:
    return {
        "payroll_run_code": result.payroll_run_code,
        "pay_period": result.pay_period,
        "lifecycle_status": result.lifecycle_status,
        "total_payslips": result.total_payslips,
        "draft_count": result.draft_count,
        "reviewed_count": result.reviewed_count,
        "rejected_count": result.rejected_count,
        "published_count": result.published_count,
        "financial_published_payslip_count": result.financial_published_payslip_count,
        "gross_earnings": result.gross_earnings,
        "total_deductions": result.total_deductions,
        "net_pay": result.net_pay,
    }


def _missing_employee(employee) -> dict:
    return {
        "employee_user_id": str(employee.user_id),
        "first_name": employee.firstName,
        "last_name": employee.lastName,
    }


def _completeness_view(payroll_run, missing_basis: str, offset: int, limit: int, result: dict) -> dict:
    missing = list(result["missing_employees"])[:limit]
    return {
        "payroll_run_code": str(payroll_run.payroll_run_code),
        "pay_period": payroll_run.pay_period,
        "missing_basis": missing_basis,
        "expected_employee_count": result["expected_employee_count"],
        "linked_payslip_count": result["linked_payslip_count"],
        "published_payslip_count": result["published_payslip_count"],
        "missing_employee_count": result["missing_employee_count"],
        "offset": offset,
        "limit": limit,
        "missing_employees": [_missing_employee(employee) for employee in missing],
    }


def _queue_item(item) -> dict:
    return {
        "payslip_code": item.payslip_code,
        "employee_user_id": item.employee_user_id,
        "employee_first_name": item.employee_first_name,
        "employee_last_name": item.employee_last_name,
        "pay_period": item.pay_period,
        "payslip_name": item.payslip_name,
        "lifecycle_status": item.lifecycle_status,
        "version": item.version,
        "created_at": item.created_at,
        "reviewed_at": item.reviewed_at,
        "rejected_at": item.rejected_at,
        "rejection_reason": item.rejection_reason,
        "published_at": item.published_at,
    }


def _queue_view(result, limit: int) -> dict:
    payslips = list(result.payslips)[:min(limit, _QUEUE_PAGE_LIMIT)]
    return {
        "payroll_run_code": result.payroll_run_code,
        "pay_period": result.pay_period,
        "total": result.total,
        "offset": result.offset,
        "limit": result.limit,
        "draft_count": result.draft_count,
        "reviewed_count": result.reviewed_count,
        "rejected_count": result.rejected_count,
        "published_count": result.published_count,
        "payslips": [_queue_item(item) for item in payslips],
    }


def payroll_tools(current_user: dict, db) -> list:
    """Return the Payroll tool group allowed for this signed-in user."""

    @tool("view_payslip_intent", args_schema=NoArguments)
    def view_payslip_intent() -> str:
        """Record that the signed-in user asked to view a payslip. Does not open a file."""

        def _read():
            if view_payslip.invoke({}) != VIEW_SIGNAL:
                return {"error": "Payslip view is unavailable."}
            return {"intent": "view_payslip"}

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("download_payslip_intent", args_schema=NoArguments)
    def download_payslip_intent() -> str:
        """Record that the signed-in user asked to download a payslip. Does not open a file."""

        def _read():
            if download_payslip.invoke({}) != DOWNLOAD_SIGNAL:
                return {"error": "Payslip download is unavailable."}
            return {"intent": "download_payslip"}

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("list_published_payslips", args_schema=PayslipListArguments)
    def list_published_payslips(pay_period: Optional[str] = None) -> str:
        """Read the signed-in employee's published payslips."""

        def _read():
            security.require_roles(current_user, db, (security.EMPLOYEE_ACCESS_LEVEL,))
            return _record_list(
                getPayslip(
                    current_user=current_user,
                    db=db,
                    pay_period=pay_period,
                    offset=0,
                    limit=20,
                ),
                "payslips",
                _PAYSLIP_FIELDS,
            )

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("list_my_annual_tax", args_schema=TaxArguments)
    def list_my_annual_tax(tax_year: str) -> str:
        """Read the signed-in employee's published annual tax statements."""

        def _read():
            return _record_list(
                get_my_annual_tax(tax_year=tax_year, current_user=current_user, db=db),
                "computations",
                _TAX_FIELDS,
            )

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("list_payroll_notifications", args_schema=NoArguments)
    def list_payroll_notifications() -> str:
        """Read the signed-in user's payroll notifications."""

        def _read():
            return _record_list(
                getNotifications(current_user=current_user, db=db, offset=0, limit=20),
                "notifications",
                _PAYROLL_NOTIFICATION_FIELDS,
            )

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("list_payroll_runs", args_schema=RunListArguments)
    def list_payroll_runs(lifecycle_status: Optional[str] = None) -> str:
        """Read payroll runs when the signed-in user is an active Payroll Admin."""

        def _read():
            require_active_payroll_admin(current_user, db)
            return _record_list(
                getPayrollRuns(
                    current_user=current_user,
                    db=db,
                    lifecycle_status=lifecycle_status,
                    offset=0,
                    limit=20,
                ),
                "payroll_runs",
                _PAYROLL_RUN_FIELDS,
            )

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("list_payroll_run_summary", args_schema=PayrollRunSummaryArguments)
    def list_payroll_run_summary(payroll_run_code: UUID) -> str:
        """Read totals for one payroll run. Does not open a payslip file."""

        def _read():
            require_active_payroll_admin(current_user, db)
            summary = getPayrollRunSummary(
                payroll_run_code=payroll_run_code,
                current_user=current_user,
                db=db,
            )
            return _summary_view(summary)

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("list_payroll_run_completeness", args_schema=PayrollRunCompletenessArguments)
    def list_payroll_run_completeness(
        payroll_run_code: UUID,
        missing_basis: str = "linked",
        offset: int = 0,
        limit: int = 50,
    ) -> str:
        """Read which eligible employees are missing a payslip in one payroll run."""

        def _read():
            require_active_payroll_admin(current_user, db)
            payroll_run = _payroll_run(db, payroll_run_code)
            page_limit = min(limit, _QUEUE_PAGE_LIMIT)
            result = payroll_run_completeness(
                db,
                payroll_run=payroll_run,
                missing_basis=missing_basis,
                offset=offset,
                limit=page_limit,
            )
            return _completeness_view(payroll_run, missing_basis, offset, page_limit, result)

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("list_admin_payslip_queue", args_schema=AdminPayslipQueueArguments)
    def list_admin_payslip_queue(
        payroll_run_code: UUID,
        lifecycle_status: Optional[str] = None,
        include_history: bool = False,
        offset: int = 0,
        limit: int = 20,
    ) -> str:
        """Read the payslip review queue for one payroll run. Does not download a PDF."""

        def _read():
            require_active_payroll_admin(current_user, db)
            page_limit = min(limit, _QUEUE_PAGE_LIMIT)
            queue = getAdminPayslips(
                current_user=current_user,
                db=db,
                payroll_run_code=payroll_run_code,
                lifecycle_status=lifecycle_status,
                include_history=include_history,
                offset=offset,
                limit=page_limit,
            )
            return _queue_view(queue, page_limit)

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    tools = [
        view_payslip_intent,
        download_payslip_intent,
        list_my_annual_tax,
        list_payroll_notifications,
    ]
    user = security.get_request_user(current_user, db)
    if user.accessLevel == security.EMPLOYEE_ACCESS_LEVEL:
        tools.append(list_published_payslips)
    try:
        require_active_payroll_admin(current_user, db)
    except HTTPException:
        pass
    else:
        member_id = UUID(str(current_user["member_id"]))

        @tool("propose_payroll_run_publication", args_schema=PublishPayrollRunArguments)
        def propose_payroll_run_publication(payroll_run_code: UUID) -> str:
            """Prepare publication of one payroll run. This does not publish it."""

            def _propose():
                require_active_payroll_admin({"member_id": str(member_id)}, db)
                payroll_run = db.query(nc_payroll_run).filter(
                    nc_payroll_run.payroll_run_code == payroll_run_code
                ).first()
                if payroll_run is None:
                    raise HTTPException(status_code=404, detail="Payroll run not found")
                reviewed_count = db.query(nc_payslip).filter(
                    nc_payslip.payroll_run_code == payroll_run.payroll_run_code,
                    nc_payslip.lifecycle_status == "reviewed",
                    latest_payslip_version_filter(),
                ).count()
                arguments = {"payroll_run_code": str(payroll_run.payroll_run_code)}
                preview = {
                    "action": PUBLISH_PAYROLL_RUN,
                    "payroll_run_code": str(payroll_run.payroll_run_code),
                    "pay_period": payroll_run.pay_period,
                    "lifecycle_status": payroll_run.lifecycle_status,
                    "reviewed_payslip_count": reviewed_count,
                }
                propose_confirmation(
                    member_id=member_id,
                    conversation_id=require_conversation_id(),
                    tool_name=PUBLISH_PAYROLL_RUN,
                    arguments=arguments,
                    preview=preview,
                )
                return {"confirmation_required": True, "preview": preview}

            return tool_result(db, _propose, "The payroll publication could not be prepared.")

        tools.extend([
            list_payroll_runs,
            list_payroll_run_summary,
            list_payroll_run_completeness,
            list_admin_payslip_queue,
            propose_payroll_run_publication,
        ])
    return tools
