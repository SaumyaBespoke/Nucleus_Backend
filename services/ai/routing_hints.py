"""Reusable self-service routing hints for the unified assistant.

Keyword groups map natural-language requests onto existing propose/read tools.
Hints never grant authorization and never invent fields. They only remind the
model which bound tools to call when the signed-in employee asks about their
own editable profile data.
"""

from __future__ import annotations

import re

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


# QA: "Show my latest payslip" was answered from list_published_payslips, so the
# chat never got a payslip action and no Download button appeared.
PAYSLIP_OPEN_QUESTION = re.compile(
    r"\b(show|view|see|open|download|get|send|give)\b.*\b(pay\s*slip|payslip|salary\s*slip)s?\b"
    r"|\b(pay\s*slip|payslip|salary\s*slip)s?\b.*\b(show|view|see|open|download)\b",
    re.IGNORECASE,
)
# Only the signed-in user's own payslip ("my payslip"); a named colleague is never routed here.
OWN_PAYSLIP = re.compile(r"\b(my|mine|i)\b", re.IGNORECASE)
PAYSLIP_LATEST = re.compile(r"\b(latest|last|recent|most\s+recent|current)\b", re.IGNORECASE)
PAYSLIP_HINT = (
    "Routing: this asks to see or download a payslip. Call view_payslip_intent (or download_payslip_intent "
    "for a download) now; it is the only way the Download button appears. Do not answer from "
    "list_published_payslips or earlier messages."
)
PAYSLIP_LATEST_HINT = PAYSLIP_HINT + " The user asked for the latest one: pass use_latest=true."
CALENDAR_QUESTION = re.compile(r"\b(calendar|holiday\s*list|holidays)\b", re.IGNORECASE)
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


def self_service_routing_hint(message: str, hr_editor: bool = True) -> str | None:
    """Return a routing reminder for employee self-service requests, if any."""

    text = (message or "").strip()
    if not text:
        return None
    from services.ai.employee.photo_action import wants_photo_upload

    if wants_photo_upload(text):
        return PHOTO_HINT
    if PAYSLIP_OPEN_QUESTION.search(text) and OWN_PAYSLIP.search(text) and not about_another_person(text):
        return PAYSLIP_LATEST_HINT if PAYSLIP_LATEST.search(text) else PAYSLIP_HINT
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
