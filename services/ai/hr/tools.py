"""HR Admin / Super Admin actions in chat (QA #22, #23, #24, #27, #28).

Everything HR can do on the HR screens for these tasks can now be asked in
chat. Reads answer directly; every change is only *proposed* here and shows a
Confirm card. The write happens in services.ai.hr.mutations after Confirm,
which rechecks authority.

Who gets which tools (same rules as the REST endpoints):
* find_employee, create employee, edit employee details: HR Admin, Super Admin
* holidays (add, change, delete) and leave-balance adjustments: HR Admin (central leave authority)
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import HTTPException
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, EmailStr, Field

import security
from services.ai.confirmation import ConfirmationRejected, propose_confirmation, require_conversation_id
from services.ai.errors import rollback_session, tool_result
from services.ai.identity_check import display_name, names_match
from services.ai.hr.mutations import (
    ADD_HOLIDAY,
    ADD_HOLIDAYS,
    MAX_HOLIDAYS_PER_CARD,
    ADJUST_LEAVE_BALANCE,
    CORRECT_HOLIDAY,
    REMOVE_HOLIDAY,
    MARK_ENCASHED,
    APPROVE_REMOVAL,
    CREATE_EMPLOYEE,
    REJECT_REMOVAL,
    REQUEST_REMOVAL,
    UPDATE_EMPLOYEE,
)

HR_UNAVAILABLE = "That HR action could not be prepared."
LOOKUP_UNAVAILABLE = "The employee search could not be completed."
_MAX_MATCHES = 10


# --- arguments ----------------------------------------------------------------


class FindEmployeeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=120, description="Name, email or employee code")


class AddHolidayArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holiday_date: date = Field(description="The holiday date the HR Admin gave (YYYY-MM-DD). Never guess it.")
    holiday_name: str = Field(min_length=1, max_length=100)


class HolidayItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holiday_date: date = Field(description="The date the HR Admin gave (YYYY-MM-DD). Never guess it.")
    holiday_name: str = Field(min_length=1, max_length=100)


class AddHolidaysArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holidays: list[HolidayItem] = Field(
        min_length=1, max_length=MAX_HOLIDAYS_PER_CARD,
        description="Every holiday the user asked to add in this message",
    )


class CorrectHolidayArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_holiday_date: Optional[date] = Field(
        default=None, description="Date of the holiday as it is now, if the user gave it"
    )
    current_holiday_name: Optional[str] = Field(
        default=None, min_length=1, max_length=100,
        description="Name of the holiday as it is now (e.g. Diwali), when the user named it instead of its date",
    )
    new_holiday_date: Optional[date] = Field(default=None, description="New date; omit to keep the date")
    new_holiday_name: Optional[str] = Field(
        default=None, min_length=1, max_length=100, description="New name; omit to keep the name"
    )
    reason: str = Field(default="Corrected by HR", min_length=1, max_length=500)


class RemoveHolidayArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holiday_date: Optional[date] = Field(default=None, description="Date of the holiday to delete, if the user gave it")
    holiday_name: Optional[str] = Field(
        default=None, min_length=1, max_length=100,
        description="Name of the holiday to delete, if the user gave it",
    )


class AdjustBalanceArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_code: uuid.UUID = Field(description="From find_employee")
    employee_name: str = Field(min_length=1, max_length=200)
    change_by: Optional[Decimal] = Field(
        default=None, description="Signed number of days, e.g. 6 or -2. Use this OR from_value/to_value."
    )
    from_value: Optional[Decimal] = Field(default=None, description="The number the user said it is now")
    to_value: Optional[Decimal] = Field(default=None, description="The number the user wants")
    reason: Optional[str] = Field(default=None, max_length=500)
    leave_year: Optional[int] = Field(default=None, ge=2000, le=9999)
    type_code: str = Field(default="EL", max_length=10)


class MarkEncashmentArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_code: uuid.UUID = Field(description="From find_employee")
    employee_name: str = Field(min_length=1, max_length=200)
    quantity: Optional[Decimal] = Field(
        default=None, gt=0, description="Days to mark as encashed; omit for all currently pending days"
    )


class CreateEmployeeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(min_length=1, max_length=50)
    middle_name: Optional[str] = Field(default=None, max_length=50)
    last_name: str = Field(min_length=1, max_length=50)
    email: EmailStr
    date_of_joining: Optional[date] = None
    reporting_manager_user_id: Optional[uuid.UUID] = Field(default=None, description="user_id from find_employee")
    reporting_manager_name: Optional[str] = Field(default=None, max_length=200)


class UpdateEmployeeArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_code: uuid.UUID = Field(description="From find_employee")
    employee_name: str = Field(min_length=1, max_length=200)
    mobile_number: Optional[str] = None
    alternate_contact_number: Optional[str] = None
    personal_email: Optional[EmailStr] = None
    current_address_line1: Optional[str] = None
    current_address_line2: Optional[str] = None
    current_city: Optional[str] = None
    current_state: Optional[str] = None
    current_country: Optional[str] = None
    current_postal_code: Optional[str] = None
    permanent_address_line1: Optional[str] = None
    permanent_address_line2: Optional[str] = None
    permanent_city: Optional[str] = None
    permanent_state: Optional[str] = None
    permanent_country: Optional[str] = None
    permanent_postal_code: Optional[str] = None
    same_as_current: Optional[bool] = None
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    marital_status: Optional[str] = None
    spouse_name: Optional[str] = None
    marriage_date: Optional[date] = None


class RemovalArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID = Field(description="user_id from find_employee")
    employee_name: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=500)
    last_working_date: Optional[date] = None


class RemovalListArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(default="pending", pattern="^(pending|approved|rejected|cancelled)$")


class RemovalDecisionArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: uuid.UUID = Field(description="From list_removal_requests")
    note: Optional[str] = Field(default=None, max_length=500)


_PERSONAL_KEYS = {
    "gender": "gender",
    "blood_group": "bloodGroup",
    "marital_status": "maritalStatus",
    "spouse_name": "spouseName",
    "marriage_date": "marriageDate",
}


# --- helpers --------------------------------------------------------------------


def _has_role(current_user: dict, db, levels: tuple[int, ...]) -> bool:
    try:
        user = security.require_roles(current_user, db, levels)
        return security.account_is_active(user)
    except HTTPException:
        return False
    except Exception:
        rollback_session(db)
        return False


def _reason_or_raise(exc: HTTPException) -> dict:
    """HR checks (409/422/404) carry our own plain reasons; show them instead of a generic error."""
    if exc.status_code in (404, 409, 422) and isinstance(exc.detail, str):
        return {"error": exc.detail}
    raise exc


def _mismatch(actual: str, given: str) -> dict:
    """The id the assistant used belongs to someone else: refuse, never act on the wrong person."""
    return {
        "error": (
            f"That record belongs to {actual}, not {given}. No change was prepared. "
            f"Look up {given} again and use their record."
        ),
        "refused": True,
    }


ONE_CARD_PER_MESSAGE = (
    "A Confirm card was already prepared in this message, and only one card can be prepared per "
    "message. Tell the user to confirm or cancel that card first. To add several holidays, use "
    "propose_add_holidays once with all of them."
)


def _propose(db, member_id, action: str, arguments: dict, preview: dict, levels: tuple[int, ...]):
    def _run():
        security.require_roles({"member_id": str(member_id)}, db, levels)
        try:
            propose_confirmation(
                member_id=member_id,
                conversation_id=require_conversation_id(),
                tool_name=action,
                arguments=arguments,
                preview={"action": action, **preview},
            )
        except ConfirmationRejected:
            return {"error": ONE_CARD_PER_MESSAGE, "nothing_prepared": True}
        return {"confirmation_required": True, "preview": {"action": action, **preview}}

    return _run


def _current_holiday_on(db, day: date):
    from models.leave_policy import nc_company_holiday

    return (
        db.query(nc_company_holiday)
        .filter(nc_company_holiday.holiday_date == day, nc_company_holiday.is_current.is_(True))
        .first()
    )


_HOLIDAY_YEARS = (2000, 2100)


def _holiday_date_error(day: date) -> dict | None:
    if not _HOLIDAY_YEARS[0] <= day.year <= _HOLIDAY_YEARS[1]:
        return {"error": f"Holiday dates must be between {_HOLIDAY_YEARS[0]} and {_HOLIDAY_YEARS[1]}."}
    return None


def _find_current_holiday(db, day: date | None, name: str | None):
    """The one current holiday the user means, read from the database now (never from chat history).

    Returns ``(row, None)`` or ``(None, {"error"/"clarification_needed": ...})``. A name may match
    several years (Diwali 2026 and 2027): then the HR Admin is asked which one.
    """
    from sqlalchemy import func

    from models.leave_policy import nc_company_holiday

    spoken = " ".join((name or "").split())
    if day is None and not spoken:
        return None, {"clarification_needed": True, "error": "Which holiday? Give its date or its name."}
    if day is not None:
        row = _current_holiday_on(db, day)
        if row is None:
            return None, {"error": f"There is no company holiday on {day.isoformat()}. Nothing was prepared."}
        if spoken and spoken.casefold() not in row.holiday_name.casefold():
            return None, {
                "clarification_needed": True,
                "error": (
                    f"The holiday on {day.isoformat()} is {row.holiday_name}, not {spoken}. "
                    "Ask the user which one they mean. Nothing was prepared."
                ),
            }
        return row, None
    rows = (
        db.query(nc_company_holiday)
        .filter(
            nc_company_holiday.is_current.is_(True),
            func.lower(nc_company_holiday.holiday_name).contains(spoken.casefold()),
        )
        .order_by(nc_company_holiday.holiday_date)
        .all()
    )
    if not rows:
        return None, {"error": f"No company holiday is named {spoken}. Nothing was prepared."}
    if len(rows) > 1:
        choices = ", ".join(f"{r.holiday_name} on {r.holiday_date.isoformat()}" for r in rows)
        return None, {
            "clarification_needed": True,
            "error": f"Several holidays match {spoken}: {choices}. Ask the user which date they mean.",
        }
    return rows[0], None


def find_employees(db, query: str) -> list[dict]:
    from sqlalchemy import func, or_

    from models.employeeDetails import nc_EmployeeDetails
    from models.jobDetails import nc_job_role
    from models.user import nc_user
    from services.personal_info import not_deleted

    text = query.strip()
    pattern = f"%{text.lower()}%"
    conditions = [
        func.lower(nc_EmployeeDetails.full_name).like(pattern),
        func.lower(func.concat(nc_EmployeeDetails.first_name, " ", nc_EmployeeDetails.last_name)).like(pattern),
        func.lower(nc_user.emailID).like(pattern),
    ]
    if text.isdigit():
        conditions.append(nc_EmployeeDetails.employee_code == int(text))
    rows = (
        db.query(nc_EmployeeDetails, nc_user)
        .join(nc_user, nc_user.user_id == nc_EmployeeDetails.user_id)
        .filter(not_deleted(nc_EmployeeDetails.deleted), nc_user.deleted.is_(False), or_(*conditions))
        .order_by(nc_EmployeeDetails.full_name.asc())
        .limit(_MAX_MATCHES)
        .all()
    )
    matches = []
    for employee, user in rows:
        role = db.query(nc_job_role).filter(nc_job_role.job_code == employee.job_code).first()
        manager = None
        if employee.reporting_manager_user_id:
            boss = db.get(nc_user, employee.reporting_manager_user_id)
            if boss is not None:
                manager = " ".join(p for p in (boss.firstName, boss.lastName) if p)
        matches.append({
            "name": employee.full_name
            or " ".join(p for p in (employee.first_name, employee.last_name) if p),
            "employee_code": employee.employee_code,
            "job_code": str(employee.job_code),
            "user_id": str(user.user_id),
            "work_email": user.emailID,
            "job_title": getattr(role, "job_role", None),
            "reporting_manager": manager,
            "active": security.account_is_active(user),
        })
    return matches


# --- tools ----------------------------------------------------------------------


def hr_tools(current_user: dict, db) -> list:
    """HR / Super Admin chat actions, bound only for those roles."""
    editors = (security.HR_ADMIN, security.ORGANIZATION_ADMIN)
    hr_only = (security.HR_ADMIN,)
    is_editor = _has_role(current_user, db, editors)
    is_hr = _has_role(current_user, db, hr_only)
    if not is_editor:
        return []
    member_id = uuid.UUID(str(current_user["member_id"]))
    tools = []

    @tool("find_employee", args_schema=FindEmployeeArguments)
    def find_employee(query: str) -> str:
        """Find employees by name, email or employee code. Returns job_code and user_id for HR actions."""

        def _read():
            security.require_roles(current_user, db, editors)
            matches = find_employees(db, query)
            return {"matches": matches, "count": len(matches)}

        return tool_result(db, _read, LOOKUP_UNAVAILABLE)

    @tool("propose_create_employee", args_schema=CreateEmployeeArguments)
    def propose_create_employee(
        first_name: str,
        last_name: str,
        email: str,
        middle_name: Optional[str] = None,
        date_of_joining: Optional[date] = None,
        reporting_manager_user_id: Optional[uuid.UUID] = None,
        reporting_manager_name: Optional[str] = None,
    ) -> str:
        """Prepare a new Employee login and profile. A random initial password is set on Confirm and
        never shown; the person signs in with their work email. This only shows a Confirm card."""

        def _check():
            from services.people_admin import _email_taken

            if _email_taken(db, email):
                return {"error": "A user with this email already exists."}
            if reporting_manager_user_id is not None:
                from models.user import nc_user

                boss = db.get(nc_user, reporting_manager_user_id)
                if boss is None or not security.account_is_active(boss):
                    return {"error": "The reporting manager is not an active user. Use find_employee first."}
            arguments = {
                "first_name": first_name.strip(),
                "middle_name": (middle_name or "").strip() or None,
                "last_name": last_name.strip(),
                "email": str(email).strip().lower(),
                "date_of_joining": date_of_joining.isoformat() if date_of_joining else None,
                "reporting_manager_user_id": str(reporting_manager_user_id) if reporting_manager_user_id else None,
                "reporting_manager_name": reporting_manager_name,
            }
            preview = {
                "name": " ".join(p for p in (arguments["first_name"], arguments["middle_name"], arguments["last_name"]) if p),
                "email": arguments["email"],
                "role": "Employee",
                "date_of_joining": arguments["date_of_joining"],
                "reporting_manager": reporting_manager_name,
                "sign_in": "Work email; no password is shared in chat",
            }
            return _propose(db, member_id, CREATE_EMPLOYEE, arguments, preview, editors)()

        return tool_result(db, _check, HR_UNAVAILABLE)

    @tool("propose_update_employee_details", args_schema=UpdateEmployeeArguments)
    def propose_update_employee_details(job_code: uuid.UUID, employee_name: str, **fields) -> str:
        """Prepare changes to another employee's contact or personal details (phone, emails, addresses,
        gender, blood group, marital status, spouse name, marriage date). Name, date of birth and
        nationality cannot be changed here. This only shows a Confirm card."""

        def _check():
            from services.employee.ai_payload_validation import (
                validated_contact_payload,
                validated_demographics_payload,
            )
            from services.employee.hr_updates import employee_by_job_code, split_changes

            try:
                employee = employee_by_job_code(db, job_code)
            except HTTPException as exc:
                return _reason_or_raise(exc)
            changes = {}
            for key, value in fields.items():
                if value is None:
                    continue
                changes[_PERSONAL_KEYS.get(key, key)] = (
                    value.isoformat() if isinstance(value, date) else str(value) if key == "personal_email" else value
                )
            try:
                contact, personal = split_changes(changes)
                if contact:
                    validated_contact_payload(contact)
                if personal:
                    validated_demographics_payload(personal)
            except HTTPException as exc:
                return _reason_or_raise(exc)
            arguments = {"job_code": str(employee.job_code), "changes": changes}
            preview = {"employee_name": display_name(employee), "employee_code": employee.employee_code, **changes}
            return _propose(db, member_id, UPDATE_EMPLOYEE, arguments, preview, editors)()

        return tool_result(db, _check, HR_UNAVAILABLE)

    @tool("propose_employee_removal", args_schema=RemovalArguments)
    def propose_employee_removal(
        user_id: uuid.UUID, employee_name: str, reason: str, last_working_date: Optional[date] = None
    ) -> str:
        """Prepare removing (deactivating) an employee. From an HR Admin it becomes a request a Super
        Admin must approve; from a Super Admin it removes them on Confirm. History is kept. A reason is
        required. This only shows a Confirm card."""

        def _check():
            from services.people_removal import check_removable

            actor = security.require_roles(current_user, db, editors)
            try:
                target, profile = check_removable(db, actor=actor, target_user_id=user_id)
            except HTTPException as exc:
                return _reason_or_raise(exc)
            from services.people_removal import _name as removal_name

            # The card names the person from the database; a name that does not match the id is refused.
            actual = removal_name(target, profile)
            who = profile if profile is not None else SimpleNamespace(full_name=actual, first_name=target.firstName,
                                                                      last_name=target.lastName)
            if employee_name and not names_match(employee_name, who):
                return _mismatch(actual, employee_name)
            direct = actor.accessLevel == security.ORGANIZATION_ADMIN
            arguments = {
                "target_user_id": str(target.user_id),
                "reason": reason.strip(),
                "last_working_date": last_working_date.isoformat() if last_working_date else None,
            }
            preview = {
                "employee_name": actual,
                "employee_code": profile.employee_code if profile is not None else None,
                "reason": reason.strip(),
                "last_working_date": arguments["last_working_date"],
                "what_happens": (
                    "Removed on Confirm: they can no longer sign in; history is kept."
                    if direct
                    else "Sent to a Super Admin for approval. Nothing changes until they approve."
                ),
            }
            return _propose(db, member_id, REQUEST_REMOVAL, arguments, preview, editors)()

        return tool_result(db, _check, HR_UNAVAILABLE)

    @tool("list_removal_requests", args_schema=RemovalListArguments)
    def list_removal_requests(status: str = "pending") -> str:
        """List employee removal requests (Super Admin: all; HR Admin: the ones they raised), with who
        requested and who decided. status: 'pending' (waiting, the default), 'approved' (removed),
        'rejected' or 'cancelled'. For questions about past removals ('who approved', 'was X removed'),
        call it with 'approved' and 'rejected', not only 'pending'."""

        def _read():
            from services.people_removal import list_removal_requests as list_requests

            rows = list_requests(db, current_user=current_user, status=status)
            return {"requests": rows, "count": len(rows)}

        return tool_result(db, _read, LOOKUP_UNAVAILABLE)

    tools.extend([
        find_employee,
        propose_create_employee,
        propose_update_employee_details,
        propose_employee_removal,
        list_removal_requests,
    ])

    if _has_role(current_user, db, (security.ORGANIZATION_ADMIN,)):
        approver = (security.ORGANIZATION_ADMIN,)

        def _decision(action: str, request_id: uuid.UUID, note: Optional[str]):
            def _check():
                from models.employee_removal import nc_employee_removal_request

                row = db.get(nc_employee_removal_request, request_id)
                if row is None or row.status != "pending":
                    return {"error": "That removal request is not waiting for a decision."}
                arguments = {"request_id": str(request_id), "note": (note or "").strip() or None}
                preview = {
                    "employee_name": row.target_name,
                    "reason": row.reason,
                    "decision": "Approve: deactivate the account" if action == APPROVE_REMOVAL else "Reject",
                    "note": arguments["note"],
                }
                return _propose(db, member_id, action, arguments, preview, approver)()

            return tool_result(db, _check, HR_UNAVAILABLE)

        @tool("propose_approve_removal", args_schema=RemovalDecisionArguments)
        def propose_approve_removal(request_id: uuid.UUID, note: Optional[str] = None) -> str:
            """Super Admin: prepare approving a pending removal request. Shows a Confirm card."""
            return _decision(APPROVE_REMOVAL, request_id, note)

        @tool("propose_reject_removal", args_schema=RemovalDecisionArguments)
        def propose_reject_removal(request_id: uuid.UUID, note: Optional[str] = None) -> str:
            """Super Admin: prepare rejecting a pending removal request. Shows a Confirm card."""
            return _decision(REJECT_REMOVAL, request_id, note)

        tools.extend([propose_approve_removal, propose_reject_removal])

    if not is_hr:
        return tools

    @tool("propose_add_holiday", args_schema=AddHolidayArguments)
    def propose_add_holiday(holiday_date: date, holiday_name: str) -> str:
        """Prepare adding one company holiday. This only shows a Confirm card."""

        def _check():
            invalid = _holiday_date_error(holiday_date)
            if invalid:
                return invalid
            if not holiday_name.strip():
                return {"clarification_needed": True, "error": "What is the holiday called?"}
            existing = _current_holiday_on(db, holiday_date)
            if existing is not None:
                return {"error": f"{existing.holiday_name} is already a holiday on {holiday_date.isoformat()}."}
            arguments = {"holiday_date": holiday_date.isoformat(), "holiday_name": holiday_name.strip()}
            preview = {"holiday_name": holiday_name.strip(), "holiday_date": holiday_date.isoformat(),
                       "day": holiday_date.strftime("%A")}
            return _propose(db, member_id, ADD_HOLIDAY, arguments, preview, hr_only)()

        return tool_result(db, _check, HR_UNAVAILABLE)

    @tool("propose_add_holidays", args_schema=AddHolidaysArguments)
    def propose_add_holidays(holidays: list[HolidayItem]) -> str:
        """Prepare adding several company holidays at once. Shows ONE Confirm card listing them all.

        Dates that already have a holiday, repeated dates and dates outside 2000-2100 are left off
        the card and returned under not_on_card, so they can be named to the user.
        """

        def _check():
            on_card: list[dict] = []
            not_on_card: list[dict] = []
            seen: set[date] = set()
            for item in holidays:
                day, name = item.holiday_date, item.holiday_name.strip()
                problem = None
                if not name:
                    problem = "no holiday name given"
                elif (invalid := _holiday_date_error(day)) is not None:
                    problem = invalid["error"]
                elif day in seen:
                    problem = "this date is listed twice in the request"
                elif (existing := _current_holiday_on(db, day)) is not None:
                    problem = f"already a company holiday ({existing.holiday_name}); no duplicate added"
                if problem:
                    not_on_card.append({"holiday_name": name, "holiday_date": day.isoformat(), "reason": problem})
                    continue
                seen.add(day)
                on_card.append({"holiday_name": name, "holiday_date": day.isoformat(), "day": day.strftime("%A")})
            if not on_card:
                return {"error": "None of these holidays can be added.", "not_on_card": not_on_card}
            arguments = {"holidays": [{"holiday_date": h["holiday_date"], "holiday_name": h["holiday_name"]}
                                      for h in on_card]}
            preview = {"holidays": on_card}
            if not_on_card:
                preview["not_added"] = not_on_card
            result = _propose(db, member_id, ADD_HOLIDAYS, arguments, preview, hr_only)()
            if not_on_card and isinstance(result, dict) and "error" not in result:
                result["not_on_card"] = not_on_card
            return result

        return tool_result(db, _check, HR_UNAVAILABLE)

    @tool("propose_correct_holiday", args_schema=CorrectHolidayArguments)
    def propose_correct_holiday(
        current_holiday_date: Optional[date] = None,
        current_holiday_name: Optional[str] = None,
        new_holiday_date: Optional[date] = None,
        new_holiday_name: Optional[str] = None,
        reason: str = "Corrected by HR",
    ) -> str:
        """Prepare moving or renaming an existing company holiday. This only shows a Confirm card.

        Identify the holiday by its current date or its name; give the new date and/or new name.
        """

        def _check():
            original, problem = _find_current_holiday(db, current_holiday_date, current_holiday_name)
            if problem:
                return problem
            target_date = new_holiday_date or original.holiday_date
            target_name = (new_holiday_name or "").strip() or original.holiday_name
            if (target_date, target_name) == (original.holiday_date, original.holiday_name):
                return {"clarification_needed": True,
                        "error": "What should change: the date, the name, or both? Nothing was prepared."}
            invalid = _holiday_date_error(target_date)
            if invalid:
                return invalid
            occupied = _current_holiday_on(db, target_date)
            if occupied is not None and occupied.holiday_id != original.holiday_id:
                return {"error": f"{occupied.holiday_name} is already a holiday on {target_date.isoformat()}."}
            arguments = {
                "holiday_id": str(original.holiday_id),
                "holiday_date": target_date.isoformat(),
                "holiday_name": target_name,
                "reason": reason.strip(),
                "previous_date": original.holiday_date.isoformat(),
                "previous_name": original.holiday_name,
            }
            preview = {
                "from": f"{original.holiday_name} on {original.holiday_date.isoformat()} ({original.holiday_date:%A})",
                "to": f"{target_name} on {target_date.isoformat()} ({target_date:%A})",
                "reason": reason.strip(),
            }
            return _propose(db, member_id, CORRECT_HOLIDAY, arguments, preview, hr_only)()

        return tool_result(db, _check, HR_UNAVAILABLE)

    @tool("propose_remove_holiday", args_schema=RemoveHolidayArguments)
    def propose_remove_holiday(holiday_date: Optional[date] = None, holiday_name: Optional[str] = None) -> str:
        """Prepare deleting one company holiday, found by its date or name. This only shows a Confirm card."""

        def _check():
            row, problem = _find_current_holiday(db, holiday_date, holiday_name)
            if problem:
                return problem
            arguments = {
                "holiday_id": str(row.holiday_id),
                "holiday_date": row.holiday_date.isoformat(),
                "holiday_name": row.holiday_name,
            }
            preview = {
                "holiday_name": row.holiday_name,
                "holiday_date": row.holiday_date.isoformat(),
                "day": row.holiday_date.strftime("%A"),
                "effect": "It will no longer be a company holiday. Leave already requested is not changed.",
            }
            return _propose(db, member_id, REMOVE_HOLIDAY, arguments, preview, hr_only)()

        return tool_result(db, _check, HR_UNAVAILABLE)

    @tool("propose_leave_balance_adjustment", args_schema=AdjustBalanceArguments)
    def propose_leave_balance_adjustment(
        job_code: uuid.UUID,
        employee_name: str,
        change_by: Optional[Decimal] = None,
        from_value: Optional[Decimal] = None,
        to_value: Optional[Decimal] = None,
        reason: Optional[str] = None,
        leave_year: Optional[int] = None,
        type_code: str = "EL",
    ) -> str:
        """Prepare adding or removing leave days for one employee (an HR adjustment on the available
        balance). Pass change_by, or from_value and to_value ('change from 24 to 30'); the tool does
        the arithmetic. This only shows a Confirm card."""

        def _check():
            from services.employee.hr_updates import employee_by_job_code
            from services.leave.balance_service import BalanceNotFound, get_balance

            # Authority first, then the employee from the database; the model's name must match it.
            security.require_roles(current_user, db, hr_only)
            try:
                employee = employee_by_job_code(db, job_code)
            except HTTPException as exc:
                return _reason_or_raise(exc)
            actual = display_name(employee)
            if not names_match(employee_name, employee):
                return _mismatch(actual, employee_name)
            if change_by is not None and (from_value is not None or to_value is not None):
                return {"error": "Give either change_by or from_value and to_value, not both."}
            if change_by is not None:
                delta = Decimal(change_by)
            elif from_value is not None and to_value is not None:
                delta = Decimal(to_value) - Decimal(from_value)
            else:
                return {"error": "Say how many days to add or remove, or the current and new numbers."}
            if delta == 0:
                return {"error": "That is no change."}
            year = leave_year or datetime.now(timezone.utc).year
            try:
                balance = get_balance(db, job_code=job_code, type_code=type_code, leave_year=year)
                available = balance.available_quantity
                entitled = balance.entitled_quantity
            except BalanceNotFound:
                if delta < 0:
                    return {"error": f"{actual} has no {type_code} balance for {year} to reduce."}
                available, entitled = Decimal(0), None
            if delta < 0 and available < -delta:
                return {"error": f"{actual} has only {available} days available, so {-delta} cannot be removed."}
            note = reason.strip() if reason and reason.strip() else (
                f"HR adjustment from chat: {from_value} to {to_value}" if from_value is not None
                else f"HR adjustment from chat: {'+' if delta > 0 else ''}{delta} days"
            )
            arguments = {
                "job_code": str(job_code),
                "employee_name": actual,
                "type_code": type_code,
                "leave_year": year,
                "quantity": str(delta),
                "reason": note,
                "token": uuid.uuid4().hex,
                "available_before": str(available),
            }
            preview = {
                "employee_name": actual,
                "employee_code": employee.employee_code,
                "leave_type": type_code,
                "leave_year": year,
                "available_now": str(available),
                "change": f"{'+' if delta > 0 else ''}{delta}",
                "available_after": str(available + delta),
                "reason": note,
                "note": (
                    f"This changes the available balance. The yearly entitlement ({entitled}) in the leave "
                    "policy is not changed." if entitled is not None else "This adds an HR credit."
                ),
            }
            return _propose(db, member_id, ADJUST_LEAVE_BALANCE, arguments, preview, hr_only)()

        return tool_result(db, _check, HR_UNAVAILABLE)

    @tool("propose_leave_encashment", args_schema=MarkEncashmentArguments)
    def propose_leave_encashment(
        job_code: uuid.UUID, employee_name: str, quantity: Optional[Decimal] = None
    ) -> str:
        """Prepare marking an employee's pending Earned Leave encashment as encashed (HR Admin only).
        Pending encashment is the EL above the 60-day maximum. This only shows a Confirm card; nothing
        changes until the HR Admin presses Confirm. Nucleus records the encashment; it does not pay."""

        def _check():
            from services.employee.hr_updates import employee_by_job_code
            from services.leave.encashment_service import employee_encashment
            from services.leave.encashment_service import employee_name as stored_name

            security.require_roles(current_user, db, hr_only)
            try:
                employee = employee_by_job_code(db, job_code)
            except HTTPException as exc:
                return _reason_or_raise(exc)
            actual = stored_name(employee)
            if not names_match(employee_name, employee):
                return _mismatch(actual, employee_name)
            summary = employee_encashment(db, actor_user_id=member_id, job_code=job_code)
            pending = summary.pending_encashment
            if pending <= 0:
                return {"error": f"{actual} has no pending encashment (EL position {summary.position} of a "
                                 f"{summary.maximum}-day maximum)."}
            amount = summary.encashable if quantity is None else Decimal(quantity)
            if amount <= 0:
                return {"error": "The pending days are held by a pending leave request; decide that request first."}
            if amount > pending:
                return {"error": f"{actual} has only {pending} days pending encashment."}
            if amount > summary.encashable:
                return {"error": f"Only {summary.encashable} of the pending days are not held by a pending leave request."}
            arguments = {
                "job_code": str(job_code),
                "employee_name": actual,
                "quantity": str(amount),
                "expected_pending": str(pending),
                "request_key": uuid.uuid4().hex,
            }
            preview = {
                "employee_name": actual,
                "employee_code": employee.employee_code,
                "el_position_now": str(summary.position),
                "maximum_balance": str(summary.maximum),
                "pending_encashment_now": str(pending),
                "mark_as_encashed": str(amount),
                "pending_after": str(pending - amount),
                "el_position_after": str(summary.position - amount),
                "note": "Records that these days were encashed and paid outside Nucleus. "
                        "Nucleus does not calculate or make any payment.",
            }
            return _propose(db, member_id, MARK_ENCASHED, arguments, preview, hr_only)()

        return tool_result(db, _check, HR_UNAVAILABLE)

    tools.extend([propose_add_holiday, propose_add_holidays, propose_correct_holiday, propose_remove_holiday,
                  propose_leave_balance_adjustment,
                  propose_leave_encashment])
    return tools
