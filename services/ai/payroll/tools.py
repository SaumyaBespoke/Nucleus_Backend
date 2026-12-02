"""Payroll tools for the unified Nucleus assistant.

Own published payslip reads are available to every authenticated member and
are always scoped to the signed-in member id. Payroll Admin queue and
publication tools remain role-gated. View/download intents resolve an owned
payslip and record a structured client action; they do not stream PDF bytes.
"""

from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

import security
from endpoints.payroll.admin_payslip_queue import getAdminPayslips
from endpoints.payroll.notifications import getNotifications
from endpoints.payroll.runs import getPayrollRunSummary, getPayrollRuns
from endpoints.payroll.tax import get_my_annual_tax
from models.payroll.payslips import nc_payslip
from models.payroll.runs import nc_payroll_run
from services.ai.confirmation import propose_confirmation, require_conversation_id
from services.ai.errors import tool_result
from services.ai.payroll.mutations import PUBLISH_PAYROLL_RUN
from services.ai.payslip.actions import PayslipAction, record_payslip_action
from services.ai.payslip.chat import DOWNLOAD_SIGNAL, VIEW_SIGNAL, download_payslip, view_payslip
from services.payroll.access import require_payslip_workflow_operator
from services.payroll.own_payslips import (
    list_own_published_payslips,
    own_published_payslip_detail,
    resolve_own_published_payslip,
)
from services.payroll.payslip_versions import latest_payslip_version_filter
from services.payroll.workflow import payroll_run_completeness


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PayslipListArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pay_period: Optional[str] = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


_LATEST_HELP = (
    "True only when the user explicitly asked for their latest, last or most recent payslip. "
    "Otherwise leave false: with several payslips and no month, the tool asks which month."
)


class PayslipDetailArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pay_period: Optional[str] = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    payslip_code: Optional[UUID] = None
    use_latest: bool = Field(default=False, description=_LATEST_HELP)


class PayslipIntentArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pay_period: Optional[str] = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    payslip_code: Optional[UUID] = None
    use_latest: bool = Field(default=False, description=_LATEST_HELP)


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
    """Copy only the named fields. Every name is required."""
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


# Pay figures never reach the assistant (QA #3): no gross, deductions, net pay
# or line amounts. The real figures stay in the payslip PDF, which the owner
# opens with the View/Download buttons through the employee download route.
_PAYSLIP_FIELDS = (
    "payslip_code",
    "pay_period",
    "payslip_name",
    "version",
    "published_at",
    "lifecycle_status",
    "has_document",
)
_PAYSLIP_DETAIL_FIELDS = _PAYSLIP_FIELDS
AMOUNTS_NOT_IN_CHAT = (
    "Pay figures are not shown in chat. They are in the payslip PDF, "
    "which the user opens with the View or Download button."
)
_PERIOD_CHOICE_LIMIT = 24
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
    payslips = list(result.payslips)[: min(limit, _QUEUE_PAGE_LIMIT)]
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


def _own_member_id(current_user: dict, db) -> UUID:
    user = security.get_request_user(current_user, db)
    return UUID(str(user.user_id))


def period_choice(
    db,
    member_id: UUID,
    *,
    pay_period: Optional[str],
    payslip_code: Optional[UUID],
    use_latest: bool,
) -> Optional[dict]:
    """Ask which month instead of guessing when several payslips exist (QA #4).

    Returns None when the request already names one payslip, the user asked for
    the latest, or there is at most one published month to choose from.
    """
    if pay_period or payslip_code is not None or use_latest:
        return None
    listed = list_own_published_payslips(db, member_id, offset=0, limit=_PERIOD_CHOICE_LIMIT)
    periods = list(dict.fromkeys(row["pay_period"] for row in listed["payslips"]))
    if len(periods) <= 1:
        return None
    return {
        "found": False,
        "needs_pay_period": True,
        "available_pay_periods": periods,
        "message": (
            "More than one payslip is published. Ask the user which month they want, "
            "listing these months by name (for example October 2026). Do not choose one yourself."
        ),
    }


def _intent_payload(
    current_user: dict,
    db,
    *,
    intent: str,
    signal: str,
    expected: str,
    pay_period: Optional[str],
    payslip_code: Optional[UUID],
    use_latest: bool = False,
) -> dict:
    if signal != expected:
        return {"error": f"Payslip {intent.split('_')[0]} is unavailable."}
    member_id = _own_member_id(current_user, db)
    choice = period_choice(
        db, member_id, pay_period=pay_period, payslip_code=payslip_code, use_latest=use_latest
    )
    if choice is not None:
        return {"intent": intent, **choice}
    try:
        payslip = resolve_own_published_payslip(
            db,
            member_id,
            payslip_code=payslip_code,
            pay_period=pay_period,
        )
    except HTTPException as exc:
        if exc.status_code == 404:
            return {
                "intent": intent,
                "found": False,
                "message": "No published payslip is available for this request.",
            }
        raise
    detail = own_published_payslip_detail(
        db,
        member_id,
        payslip_code=payslip.payslip_code,
    )
    record_payslip_action(
        PayslipAction(
            intent=intent,
            payslip_code=payslip.payslip_code,
            pay_period=payslip.pay_period,
            has_document=bool(detail.get("has_document")),
        )
    )
    return {
        "intent": intent,
        "found": True,
        "payslip": _allow(detail, _PAYSLIP_DETAIL_FIELDS),
        "amounts": AMOUNTS_NOT_IN_CHAT,
        "document_available": bool(detail.get("has_document")),
        "client_action": intent if detail.get("has_document") else None,
    }


def payroll_tools(current_user: dict, db) -> list:
    """Return the Payroll tool group allowed for this signed-in user."""

    # Refuse deleted/inactive accounts before registering any payroll tools.
    security.get_request_user(current_user, db)

    @tool("view_payslip_intent", args_schema=PayslipIntentArguments)
    def view_payslip_intent(
        pay_period: Optional[str] = None,
        payslip_code: Optional[UUID] = None,
        use_latest: bool = False,
    ) -> str:
        """Resolve the signed-in member's published payslip for viewing in the chat UI.

        Returns the payslip's month and whether a document action can be offered,
        never pay figures. With several payslips and no month, it asks which month.
        Does not stream PDF bytes.
        """

        def _read():
            return _intent_payload(
                current_user,
                db,
                intent="view_payslip",
                signal=view_payslip.invoke({}),
                expected=VIEW_SIGNAL,
                pay_period=pay_period,
                payslip_code=payslip_code,
                use_latest=use_latest,
            )

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("download_payslip_intent", args_schema=PayslipIntentArguments)
    def download_payslip_intent(
        pay_period: Optional[str] = None,
        payslip_code: Optional[UUID] = None,
        use_latest: bool = False,
    ) -> str:
        """Resolve the signed-in member's published payslip for download in the chat UI.

        Returns the payslip's month and whether a document action can be offered,
        never pay figures. With several payslips and no month, it asks which month.
        Does not stream PDF bytes.
        """

        def _read():
            return _intent_payload(
                current_user,
                db,
                intent="download_payslip",
                signal=download_payslip.invoke({}),
                expected=DOWNLOAD_SIGNAL,
                pay_period=pay_period,
                payslip_code=payslip_code,
                use_latest=use_latest,
            )

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("list_published_payslips", args_schema=PayslipListArguments)
    def list_published_payslips(pay_period: Optional[str] = None) -> str:
        """List the signed-in member's published payslips (months and status, no pay figures)."""

        def _read():
            member_id = _own_member_id(current_user, db)
            view = _record_list(
                list_own_published_payslips(
                    db,
                    member_id,
                    pay_period=pay_period,
                    offset=0,
                    limit=20,
                ),
                "payslips",
                _PAYSLIP_FIELDS,
            )
            view["amounts"] = AMOUNTS_NOT_IN_CHAT
            months = list(dict.fromkeys(row["pay_period"] for row in view["payslips"]))
            if pay_period is None and len(months) > 1:
                # The model must not pick a month itself after listing (QA #4, live test).
                view["needs_pay_period"] = True
                view["available_pay_periods"] = months
                view["message"] = (
                    "Several payslips exist. If the user wants to see or download one, ask which month "
                    "they want and wait for the answer; do not choose a month or call view_payslip_intent yet."
                )
            return view

        return tool_result(db, _read, PAYROLL_UNAVAILABLE)

    @tool("get_my_payslip_details", args_schema=PayslipDetailArguments)
    def get_my_payslip_details(
        pay_period: Optional[str] = None,
        payslip_code: Optional[UUID] = None,
        use_latest: bool = False,
    ) -> str:
        """Read one owned payslip's month, status and document availability.

        Pay figures are never returned: they are only in the payslip PDF.
        With several payslips and no month, it asks which month.
        """

        def _read():
            member_id = _own_member_id(current_user, db)
            choice = period_choice(
                db, member_id, pay_period=pay_period, payslip_code=payslip_code, use_latest=use_latest
            )
            if choice is not None:
                return choice
            detail = own_published_payslip_detail(
                db,
                member_id,
                payslip_code=payslip_code,
                pay_period=pay_period,
            )
            return {**_allow(detail, _PAYSLIP_DETAIL_FIELDS), "amounts": AMOUNTS_NOT_IN_CHAT}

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
        """Read payroll runs when the signed-in user is an active Payroll Admin or Super Admin."""

        def _read():
            require_payslip_workflow_operator(current_user, db)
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
            require_payslip_workflow_operator(current_user, db)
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
            require_payslip_workflow_operator(current_user, db)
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
            require_payslip_workflow_operator(current_user, db)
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
        list_published_payslips,
        get_my_payslip_details,
        view_payslip_intent,
        download_payslip_intent,
        list_my_annual_tax,
        list_payroll_notifications,
    ]
    try:
        require_payslip_workflow_operator(current_user, db)
    except HTTPException:
        pass
    else:
        member_id = UUID(str(current_user["member_id"]))

        @tool("propose_payroll_run_publication", args_schema=PublishPayrollRunArguments)
        def propose_payroll_run_publication(payroll_run_code: UUID) -> str:
            """Prepare publication of one payroll run. This does not publish it."""

            def _propose():
                require_payslip_workflow_operator({"member_id": str(member_id)}, db)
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
