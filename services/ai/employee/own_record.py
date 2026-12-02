"""Label on own-profile Confirm cards saying whose record changes.

Live QA (#23): an HR Admin asked to change another employee's blood group and
the model used the own-profile tool. The card did not say whose record it was,
so confirming would have changed the HR Admin's own profile. Every own-record
card now names the signed-in person.
"""

from __future__ import annotations

import security


def own_record_label(member_id, db) -> str:
    try:
        user = security.get_request_user({"member_id": str(member_id)}, db)
        name = " ".join(p for p in (user.firstName, user.lastName) if p and p != "None").strip()
    except Exception:
        name = ""
    return f"Your own profile ({name})" if name else "Your own profile"
