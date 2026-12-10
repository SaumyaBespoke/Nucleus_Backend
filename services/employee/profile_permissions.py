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

_OWN = [
    ("Contact details (phone, alternate number, personal email, addresses)", EDITABLE,
     "Profile page (Edit contact) or ask the assistant; you confirm the change."),
    ("Personal details (gender, blood group, marital status, spouse name, marriage date)", EDITABLE,
     "Profile page (Edit demographics) or ask the assistant; you confirm the change."),
    ("Emergency contacts", EDITABLE, "Profile page or ask the assistant (add, update, delete)."),
    ("Family members", EDITABLE, "Profile page or ask the assistant (add, update, delete)."),
    ("Education", EDITABLE, "Profile page or ask the assistant (add, update, delete)."),
    ("Previous employment", EDITABLE, "Profile page or ask the assistant (add, update, delete)."),
    ("Nominees", EDITABLE, "Profile page or ask the assistant (add, update, delete)."),
    ("Profile photo", EDITABLE, "Profile page (Update photo), or ask the assistant for the upload button."),
    ("Legal name (first, middle, last)", APPROVAL,
     "Submit a name-change request (profile page or assistant). An HR Admin approves it; "
     "an HR Admin's own request is decided by another HR Admin."),
    ("Father's name, mother's name, disability details, consent", HR_WORKFLOW,
     "Updated by an HR Admin or Super Admin on your record (another HR Admin or Super Admin for "
     "their own record). Not self-service."),
    ("Bank details", HR_WORKFLOW,
     "Updated by an HR Admin or Super Admin through the HR records process (another HR Admin or "
     "Super Admin for their own record). Never through the assistant."),
    ("Government and statutory IDs (Aadhaar, PAN, passport, driving licence, voter ID, UAN, PF, ESI, PRAN)", HR_WORKFLOW,
     "Updated by an HR Admin or Super Admin through the HR records process (another HR Admin or "
     "Super Admin for their own record). Never through the assistant."),
    ("Joining date, last working date, reporting manager", HR_WORKFLOW,
     "Changed by an HR Admin through the employment workflow (another HR Admin for an HR Admin's "
     "own record)."),
    ("Date of birth, nationality", UNSUPPORTED,
     "No role can change these in Nucleus yet; a secure HR correction process is still to be built."),
]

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


def profile_edit_permissions(db, member_id, scope: str) -> dict:
    """The permission table for ``scope`` ("own" or "other") as seen by the signed-in user."""
    user = security.get_request_user({"member_id": str(member_id)}, db)
    level = security.effective_access_level(user.accessLevel)
    editor = level in EMPLOYEE_RECORD_EDITORS
    if scope == "own":
        return {
            "scope": "your own profile",
            "note": "Same rules for every role: HR Admin and Super Admin get no extra rights on their own profile.",
            "fields": _rows(_OWN),
        }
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
