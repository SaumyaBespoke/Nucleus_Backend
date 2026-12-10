"""Who can change which profile field, and how: one source of truth for the assistant.

Two scenarios that must not be confused:

* ``own``   - any signed-in user (HR Admin included) changing their OWN profile. Holding the
  HR Admin or Super Admin role adds no self-service rights.
* ``other`` - an HR Admin or Super Admin changing ANOTHER employee's record. Recruiters and
  everyone else have no access to other employees' records.

Every entry describes what the backend enforces today (REST routes, chat tools, screens).
A field without a chat action is not "impossible": the entry says where it IS supported.
No employee data is read here; the answer is the same for every employee.
"""

from __future__ import annotations

import security
from services.personal_info import EMPLOYEE_RECORD_EDITORS

EDITABLE = "Editable directly"
HR_WORKFLOW = "Editable through a dedicated HR workflow"
APPROVAL = "Requires approval"
UNSUPPORTED = "Not currently supported"

# Own profile. One table: the self-service rows are what the user can change; the other rows are
# only NAMED to the user as "not editable through self-service" (``short``), with no HR steps.
_OWN = [
    # (field, category, how, short label used in the "not editable" sentence)
    ("Contact details (phone, alternate number, personal email, addresses)", EDITABLE,
     "Profile page (Edit contact) or ask the assistant; you confirm the change.", None),
    ("Personal details (gender, blood group, marital status, spouse name, marriage date)", EDITABLE,
     "Profile page (Edit demographics) or ask the assistant; you confirm the change.", None),
    ("Emergency contacts", EDITABLE, "Profile page or ask the assistant (add, update, delete).", None),
    ("Family members", EDITABLE, "Profile page or ask the assistant (add, update, delete).", None),
    ("Education", EDITABLE, "Profile page or ask the assistant (add, update, delete).", None),
    ("Previous employment", EDITABLE, "Profile page or ask the assistant (add, update, delete).", None),
    ("Nominees", EDITABLE, "Profile page or ask the assistant (add, update, delete).", None),
    ("Profile photo", EDITABLE, "Profile page (Update photo), or ask the assistant for the upload button.", None),
    ("Legal name (first, middle, last)", APPROVAL,
     "Submit a name-change request (profile page or assistant); your name changes after HR approves it.", None),
    ("Date of birth", UNSUPPORTED, "", "date of birth"),
    ("Nationality", UNSUPPORTED, "", "nationality"),
    ("Bank details", HR_WORKFLOW, "", "bank details"),
    ("Government and statutory IDs (Aadhaar, PAN, passport, driving licence, voter ID, UAN, PF, ESI, PRAN)",
     HR_WORKFLOW, "", "government and statutory IDs (Aadhaar, PAN, passport, UAN and similar)"),
    ("Joining date, last working date, reporting manager", HR_WORKFLOW, "",
     "employment details (joining date, last working date, reporting manager)"),
    ("Father's name, mother's name, disability details, consent", HR_WORKFLOW, "",
     "father's and mother's names, disability and consent details"),
]
SELF_SERVICE = (EDITABLE, APPROVAL)

_OTHER = [
    ("Contact details and personal details (phone, emails, addresses, gender, blood group, "
     "marital status, spouse name, marriage date)", EDITABLE,
     "Ask the assistant (find the employee, then confirm the card); also available through the HR records API."),
    ("Joining date, last working date, reporting manager", EDITABLE,
     "HR Admin only: ask the assistant (find the employee, then confirm the card). Super Admin cannot change these."),
    ("Emergency contacts, family members, education, previous employment, nominees", HR_WORKFLOW,
     "Supported by the HR records API for HR Admin and Super Admin (with the employee's code). "
     "There is no Nucleus screen or assistant action for another employee's sections yet."),
    ("Father's name, mother's name, disability details, consent", HR_WORKFLOW,
     "Supported by the HR records API (personal details update with the employee's code). "
     "No Nucleus screen or assistant action yet."),
    ("Profile photo", HR_WORKFLOW,
     "Supported by the HR records API (photo upload with the employee's code). No Nucleus screen yet."),
    ("Bank details and government IDs", HR_WORKFLOW,
     "Supported by the secure HR records API for HR Admin and Super Admin; values are stored encrypted "
     "and shown masked. Deliberately never handled by the assistant."),
    ("Employee documents", HR_WORKFLOW,
     "Supported by the HR records API (upload, list, delete with the employee's code). No Nucleus screen yet."),
    ("Legal name", APPROVAL,
     "Cannot be edited directly. The employee submits a name-change request; an HR Admin approves or "
     "rejects it with the buttons on the request card (never their own request)."),
    ("Date of birth, nationality", UNSUPPORTED,
     "No role can change these in Nucleus yet; a secure HR correction process is still to be built."),
    ("Remove (deactivate) an employee", APPROVAL,
     "HR Admin sends a removal request (assistant or People & roles); a Super Admin approves it."),
    ("Create a new employee", EDITABLE, "Assistant or People & roles > Create employee."),
]


def _rows(entries) -> list[dict]:
    return [{"field": field, "category": category, "how": how} for field, category, how in entries]


def _own_answer(recruiter: bool) -> dict:
    """The own-profile answer: what the user can change, then what is not self-service (named only)."""
    mine = [row for row in _OWN if row[1] in SELF_SERVICE]
    not_mine = [row[3] for row in _OWN if row[1] not in SELF_SERVICE]
    table = ["| What you can change | How |", "|---|---|"]
    table += [f"| {field} | {how} |" for field, _category, how, _short in mine]
    listed = ", ".join(not_mine[:-1]) + f" and {not_mine[-1]}"
    lines = [
        "Here is what you can update in your own profile:",
        "",
        *table,
        "",
        f"These are not editable through self-service: {listed}. If one of them is wrong, contact HR.",
    ]
    if recruiter:
        lines += ["", RECRUITER_NOTE]
    return {
        "scope": "your own profile",
        "answer": "\n".join(lines),
        "fields": [{"field": f, "category": c, "how": h} for f, c, h, _s in mine],
        "not_self_service": not_mine,
    }


RECRUITER_NOTE = (
    "Your Recruiter role also lets you manage job postings and referred candidates. "
    "It does not give access to other employees' profiles."
)


def profile_edit_permissions(db, member_id, scope: str) -> dict:
    """The permission table for ``scope`` ("own" or "other") as seen by the signed-in user."""
    user = security.get_request_user({"member_id": str(member_id)}, db)
    level = security.effective_access_level(user.accessLevel)
    editor = level in EMPLOYEE_RECORD_EDITORS
    if scope == "own":
        # Identical for every role (HR Admin and Super Admin get no extra rights on their own
        # profile); a Recruiter also gets one line about their recruitment work.
        return _own_answer(recruiter=level == security.RECRUITER)
    if not editor:
        return {
            "scope": "another employee's profile",
            "allowed": False,
            "note": "Only HR Admin and Super Admin can change another employee's records. "
                    "Every user can see a colleague's name, work email, phone, blood group and emergency "
                    "contact number (read-only).",
        }
    return {
        "scope": "another employee's profile",
        "allowed": True,
        "role": "HR Admin" if level == security.HR_ADMIN else "Super Admin",
        "note": "All changes are authorized and logged on the server. Your own record follows the "
                "own-profile rules, not these.",
        "fields": _rows(_OTHER),
    }
