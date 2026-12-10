"""Reusable self-service routing hints for the unified assistant.

Keyword groups map natural-language requests onto existing propose/read tools.
Hints never grant authorization and never invent fields. They only remind the
model which bound tools to call when the signed-in employee asks about their
own editable profile data.
"""

from __future__ import annotations

import re
from datetime import date

# Ordered: first match wins for overlapping phrases (e.g. "blood group" before "group").
_HINT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(blood\s*group|blood\s*type|bloodgroup)\b",
            re.IGNORECASE,
        ),
        (
            "Employee blood group is self-service. "
            "For updates call propose_update_own_demographics with bloodGroup "
            "(canonical values: A+, A-, B+, B-, AB+, AB-, O+, O-; "
            "accept spoken forms like 'B positive' by converting to B+). "
            "For reads call read_own_demographics. "
            "Never say blood group cannot be updated from chat."
        ),
    ),
    (
        re.compile(r"\b(gender|marital\s*status|married|spouse|wedding)\b", re.IGNORECASE),
        (
            "Gender, marital status, spouse name, and marriage date are self-service demographics. "
            "Call propose_update_own_demographics for updates and read_own_demographics for reads. "
            "Never refuse these as unsupported chat updates."
        ),
    ),
    (
        re.compile(
            r"\b(phone|mobile|personal\s*email|address|postal|pincode|moved|relocated)\b",
            re.IGNORECASE,
        ),
        (
            "Phone, personal email, and address are self-service contact fields. "
            "Call propose_update_own_contact for updates and read_own_contact for reads. "
            "Never say contact details cannot be updated from chat."
        ),
    ),
    (
        re.compile(r"\b(emergency\s*contact|emergency)\b", re.IGNORECASE),
        (
            "Emergency contacts are employee self-service. "
            "Use propose_add_own_emergency_contact / propose_update_own_emergency_contact / "
            "propose_delete_own_emergency_contact, or list_own_emergency_contacts to read."
        ),
    ),
    (
        re.compile(r"\b(family|dependent|father|mother|spouse|son|daughter)\b", re.IGNORECASE),
        (
            "Family details are employee self-service. "
            "Use propose_add_own_family / propose_update_own_family / propose_delete_own_family, "
            "or list_own_family to read. Prefer nominee tools only when the user asks about nominees."
        ),
    ),
    (
        re.compile(r"\b(education|degree|university|college|school|cgpa)\b", re.IGNORECASE),
        (
            "Education records are employee self-service. "
            "Use propose_add_own_education / propose_update_own_education / "
            "propose_delete_own_education, or list_own_education to read."
        ),
    ),
    (
        re.compile(
            r"\b(previous\s*employment|prior\s*employer|work\s*history|past\s*job)\b",
            re.IGNORECASE,
        ),
        (
            "Previous employment is employee self-service. "
            "Use propose_add_own_previous_employment / propose_update_own_previous_employment / "
            "propose_delete_own_previous_employment, or list_own_previous_employment to read."
        ),
    ),
    (
        re.compile(r"\b(nominee|nomination|gratuity|provident)\b", re.IGNORECASE),
        (
            "Nominees are employee self-service. "
            "Use propose_add_own_nominee / propose_update_own_nominee / propose_delete_own_nominee, "
            "or list_own_nominees to read. Family membership uses list_own_family first when needed."
        ),
    ),
    (
        re.compile(r"\b(legal\s*name|change\s*my\s*name|rename|first\s*name|last\s*name)\b", re.IGNORECASE),
        (
            "Legal name changes require propose_name_change_request. "
            "That only submits an HR approval request; the live name does not change until HR approves. "
            "Do not call propose_update_own_contact or demographics for legal name."
        ),
    ),
    (
        re.compile(
            r"\b(did you save|was (it|that) saved|confirm(ed)? (my|the)|did (the|my) .+ (update|change)|"
            r"what is my (current|new)|show my (updated|new))\b",
            re.IGNORECASE,
        ),
        (
            "After a confirmed write, or when the user asks whether a change was saved, "
            "call the matching read tool (read_own_contact, read_own_demographics, "
            "list_own_family, list_own_emergency_contacts, list_own_education, "
            "list_own_previous_employment, or list_own_nominees) and answer from that result. "
            "Never say you cannot verify a saved profile value from chat when a read tool exists."
        ),
    ),
)


# The request is about someone else: "her blood group", "Diya's phone", "for Rohan".
_OTHER_PERSON = re.compile(
    r"\b(her|his|him|their|them|she|he)\b"
    r"|\b(?i:(?!(?:it|that|what|let|there|here|who|where|how|my)['’]s\b))[A-Za-z]+['’]s\b"
    r"|\b(for|of)\s+(?!me\b|my\b|myself\b|the\b|a\b|an\b|this\b|that\b|leave\b|tomorrow\b|today\b)[A-Z][a-z]+",
)
_SELF = re.compile(r"\b(my|mine|myself|me)\b", re.IGNORECASE)

OTHER_PERSON_HINT = (
    "Routing: this request is about ANOTHER employee, not the signed-in user. Do not use any "
    "propose_*_own_* tool (those change the signed-in user's own profile). The signed-in user is an "
    "HR Admin or Super Admin and IS allowed to make this change: call find_employee for that person, "
    "then propose_update_employee_details with their job_code. Never tell them to ask an HR Admin."
)
OTHER_PERSON_NOT_ALLOWED_HINT = (
    "Routing: this request is about ANOTHER employee, not the signed-in user. Do not use any "
    "propose_*_own_* tool. Say plainly that you can only change the user's own profile, and that HR can "
    "update other employees' details."
)


TEAM_QUESTION = re.compile(
    r"\b(who\s+(is|are)\s+(working|reporting)\s+(under|to|for)\s+me"
    r"|who\s+(works|reports)\s+(under|to|for)\s+me"
    r"|working\s+under\s+me|reporting\s+to\s+me"
    r"|my\s+(team|team\s+members|direct\s+reports|reportees|reports|subordinates))\b",
    re.IGNORECASE,
)
TEAM_HINT = (
    "Routing: this asks who is in the user's team. If list_my_team is bound, call it now, even if "
    "the team was listed earlier in this conversation, and answer in one short sentence (the chat "
    "shows the people as cards). Never answer from earlier messages. If it is not bound, say the user "
    "has no direct reports."
)


TEAM_BALANCE_QUESTION = re.compile(
    r"\b(team|direct\s+reports?|reportees|people\s+under\s+me|working\s+under\s+me)\b.*"
    r"\b(balance|balances|left|remaining|how\s+many\s+leaves?)\b"
    r"|\b(balance|balances|left|remaining|how\s+many\s+leaves?)\b.*"
    r"\b(team|direct\s+reports?|reportees|people\s+under\s+me|working\s+under\s+me)\b",
    re.IGNORECASE,
)
TEAM_BALANCE_HINT = (
    "Routing: this asks for the team's leave balances. If list_team_balances is bound, call it now, "
    "even if balances were shown earlier in this conversation, and answer in one short sentence (the chat "
    "shows one table for everyone). Never answer from earlier messages."
)


def about_another_person(message: str) -> bool:
    text = (message or "").strip()
    return bool(_OTHER_PERSON.search(text)) and not _SELF.search(text)


PAYSLIP_OPEN_QUESTION = re.compile(
    r"\b(show|view|see|open|download|get|send|give)\b.*\b(pay\s*slip|payslip|salary\s*slip)s?\b"
    r"|\b(pay\s*slip|payslip|salary\s*slip)s?\b.*\b(show|view|see|open|download|available|ready)\b",
    re.IGNORECASE,
)
# Only the signed-in user's own payslip ("my payslip"); a named colleague is never routed here.
OWN_PAYSLIP = re.compile(r"\b(my|mine|i)\b", re.IGNORECASE)
PAYSLIP_LATEST = re.compile(r"\b(latest|last|recent|most\s+recent|current)\b", re.IGNORECASE)
PAYSLIP_HINT = (
    "Routing: the signed-in employee wants their own payslip. If a month is named, call check_my_payslip "
    "for it (YYYY-MM); if not, call list_my_payslips first. If nothing is available, say so plainly."
)
PAYSLIP_LATEST_HINT = "Routing: call check_my_payslip with pay_period=latest."
# QA 07-Dec: "Can I approve Diya's already approved leave?" was answered as a policy question
# with an invented policy quote. Deciding a request is a leave action, not a policy question.
LEAVE_DECISION_QUESTION = re.compile(
    r"\b(approve|approving|approval|reject|rejecting|decline)\b.*\b(leave|request)s?\b"
    r"|\b(leave|request)s?\b.*\b(approve|reject|decline)\b",
    re.IGNORECASE,
)
LEAVE_DECISION_HINT = (
    "Routing: this is about deciding a leave request assigned to the user, NOT a policy question: do not "
    "call policy tools and never quote the policy. Find the request of THE PERSON THE USER NAMED: call "
    "list_leave_approvals (pending by default); if that person has no matching pending request, call it again "
    "with status='approved' and then status='rejected'. Never act on a different person's request. If the "
    "request is not pending, say plainly that it is already <status> and that deciding it again changes nothing "
    "(no card). If it is pending, call propose_leave_approval or propose_leave_rejection (HR-routed requests: "
    "the HR versions) and ALWAYS pass employee_name as the user said it. If that person has no request assigned "
    "to the user, say so."
)
CALENDAR_QUESTION = re.compile(r"\bcalendar\b", re.IGNORECASE)
HOLIDAY_QUESTION = re.compile(r"\bholidays?\b|\bholiday\s*list\b", re.IGNORECASE)
UPCOMING_WORDS = re.compile(r"\b(upcoming|next|left|remaining|coming|rest\s+of|after\s+today|still)\b", re.IGNORECASE)
HOLIDAY_ACTION_WORDS = re.compile(r"\b(apply|cancel|add|correct|change|move|delete|remove)\b|\bleave\s+on\b", re.IGNORECASE)
# "Show the holidays": every company holiday of the year, not only the ones still to come (QA 07-Dec).
ALL_HOLIDAYS_HINT = (
    "Routing: this asks for the company holidays. Call read_holiday_calendar with upcoming_only=false "
    "(the whole year; use the year the user names, otherwise this year) and list EVERY holiday it returns "
    "in ONE Markdown table: Date (like 25 Dec 2026), Day, Holiday, Status (copy each holiday's status from "
    "the tool exactly). Do not drop past holidays and do not add leave requests. If it returns no holidays, "
    "say no company holidays are currently configured for that year; never name a holiday it did not return."
)
UPCOMING_HOLIDAYS_HINT = (
    "Routing: this asks for the holidays still to come. Call read_holiday_calendar with upcoming_only=true "
    "and list them in ONE Markdown table: Date (like 25 Dec 2026), Day, Holiday. If none are left this year, "
    "say so plainly. Never name a holiday the tool did not return."
)
NEXT_HOLIDAY_QUESTION = re.compile(r"\bnext\s+(?:company\s+|public\s+|office\s+)?holiday\b(?!s)", re.IGNORECASE)
NEXT_HOLIDAY_HINT = (
    "Routing: this asks for the next company holiday. Call read_holiday_calendar (no arguments) and answer "
    "in one sentence with its next_holiday: name, date (like 25 Dec 2026) and weekday. If next_holiday is "
    "null, say no upcoming company holidays are currently configured. Never guess a holiday."
)
NEXT_MONTH_QUESTION = re.compile(r"\bnext\s+month\b", re.IGNORECASE)


def next_month_holiday_hint(today: date | None = None) -> str:
    """Routing for 'is there a holiday next month': the month is worked out here, not by the model."""

    today = today or date.today()
    year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return (
        f"Routing: this asks about company holidays next month. Call read_holiday_calendar with year={year} "
        f"and month={month}. If it returns holidays, answer yes and list them (Date like 25 Dec 2026, Day, "
        "Holiday); if it returns none, say no company holidays are currently configured for that month. "
        "Never guess a holiday."
    )
CALENDAR_HINT = (
    "Routing: this asks for the company calendar, which is in scope. Call read_holiday_calendar and answer "
    "with ONE Markdown table of the upcoming company holidays (Date, Day, Holiday; dates like 25 Dec 2026) "
    "from today to the end of the year, plus the user's own upcoming approved or pending leave if they have any "
    "(never rejected or cancelled requests). Never list month "
    "names. End with one line: the full month view is on the Calendar page."
)


PHOTO_HINT = (
    "Routing: the user wants to add or change their own profile photo. Call offer_profile_photo_upload now "
    "and tell them to press the Upload photo button below (JPG, PNG or WEBP)."
)


# QA #9: every employee may read a colleague's name, email, phone, blood group and
# emergency contact number (read-only). Lookups go to read_colleague_details.
COLLEAGUE_DETAIL_WORDS = re.compile(
    r"\b(phone|mobile|number|contact|blood|email|e-mail|emergency|details|reach)", re.IGNORECASE
)
CHANGE_WORDS = re.compile(r"\b(change|update|edit|set|correct|fix|add|remove|delete|replace)", re.IGNORECASE)
COLLEAGUE_HINT = (
    "Routing: this asks for a colleague's basic details. Call read_colleague_details with the name "
    "the user gave and share only name, email, phone, blood group and emergency contact number "
    "(read-only). Do not refuse these five details, and never share anything else about a colleague."
)


PERMISSION_QUESTION = re.compile(
    r"\b(which|what)\b[^?]{0,40}\b(fields?|details|information|parts|sections)\b[^?]{0,60}"
    r"\b(edit|change|update|modify|manage)\b"
    r"|\b(can|may)\s+i\s+(edit|change|update|modify|manage)\b[^?]{0,40}\b(profile|record|details)\b"
    r"|\bwhat\s+can\b[^?]{0,40}\b(edit|change|update|modify|manage)\b[^?]{0,40}\b(profile|record|details)\b"
    r"|\b(edit|editing|change|update|manage)\b[^?]{0,30}\bpermissions?\b",
    re.IGNORECASE,
)
ABOUT_OTHERS = re.compile(
    r"\b(another|other|an?\s+employee'?s?|employees'?|someone(\s+else)?|staff|team\s?member|colleague)\b",
    re.IGNORECASE,
)


def profile_permissions_hint(text: str) -> str | None:
    """'Which fields can I edit?' -> the permission table, own or another employee's record."""
    if not PERMISSION_QUESTION.search(text):
        return None
    about_others = ABOUT_OTHERS.search(text) or _OTHER_PERSON.search(text)
    scope = "other" if about_others and not re.search(r"\bmy\s+own\b", text, re.IGNORECASE) else "own"
    if scope == "own":
        return (
            "Routing: this asks what the user can change in their OWN profile. Call "
            "read_profile_edit_permissions with scope='own' and reply with its answer text exactly as given. "
            "Do not add HR Admin or Super Admin editing steps."
        )
    return (
        "Routing: this asks which fields of ANOTHER employee's record can be changed. Call "
        "read_profile_edit_permissions with scope='other' and answer with ONE Markdown table (Field, Category, "
        "How) from its result, then one line from its note. Do not add, drop or re-categorise fields, and never "
        "say a field is impossible because there is no chat action."
    )


def self_service_routing_hint(message: str, hr_editor: bool = True) -> str | None:
    """Return a routing reminder for employee self-service requests, if any."""

    text = (message or "").strip()
    if not text:
        return None
    from services.ai.employee.photo_action import wants_photo_upload

    if wants_photo_upload(text):
        return PHOTO_HINT
    permissions = profile_permissions_hint(text)
    if permissions:
        return permissions
    if LEAVE_DECISION_QUESTION.search(text):
        return LEAVE_DECISION_HINT
    if PAYSLIP_OPEN_QUESTION.search(text) and OWN_PAYSLIP.search(text) and not about_another_person(text):
        return PAYSLIP_LATEST_HINT if PAYSLIP_LATEST.search(text) else PAYSLIP_HINT
    if HOLIDAY_QUESTION.search(text) and not HOLIDAY_ACTION_WORDS.search(text):
        if NEXT_MONTH_QUESTION.search(text):
            return next_month_holiday_hint()
        if NEXT_HOLIDAY_QUESTION.search(text):
            return NEXT_HOLIDAY_HINT
        return UPCOMING_HOLIDAYS_HINT if UPCOMING_WORDS.search(text) else ALL_HOLIDAYS_HINT
    if CALENDAR_QUESTION.search(text) and not re.search(r"\b(apply|cancel|add|correct|change)\b", text, re.IGNORECASE):
        # QA tracker #19: "show me the calendar" listed month names or was refused.
        return CALENDAR_HINT
    if TEAM_BALANCE_QUESTION.search(text):
        # QA #26: one consistent balances table for the whole team, always fetched fresh.
        return TEAM_BALANCE_HINT
    if TEAM_QUESTION.search(text) and not re.search(r"\bleave|balance|holiday|absent|off\b", text, re.IGNORECASE):
        # QA #20 (live): a repeated "who works under me" was answered from earlier messages
        # and dropped a team member. Always fetch the team fresh.
        return TEAM_HINT
    if (
        about_another_person(text)
        and COLLEAGUE_DETAIL_WORDS.search(text)
        and not CHANGE_WORDS.search(text)
    ):
        return COLLEAGUE_HINT
    if about_another_person(text) and any(pattern.search(text) for pattern, _ in _HINT_RULES):
        # QA #23 (live): "change her blood group" was routed to the own-profile tool.
        return OTHER_PERSON_HINT if hr_editor else OTHER_PERSON_NOT_ALLOWED_HINT
    hints: list[str] = []
    seen: set[str] = set()
    for pattern, hint in _HINT_RULES:
        if pattern.search(text) and hint not in seen:
            hints.append(hint)
            seen.add(hint)
        if len(hints) >= 3:
            break
    if not hints:
        return None
    return "Self-service routing: " + " ".join(hints)
