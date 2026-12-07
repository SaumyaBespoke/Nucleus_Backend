"""Request-scoped "Upload photo" action for the chat (QA tracker #32).

The assistant cannot receive files itself. When the user asks to add or change
their profile photo, the offer tool records this action and the chat shows an
"Upload photo" button that uploads straight to /uploadProfilePhoto for the
signed-in user. Uses a request-local mutable container (tools may run in a
copied context), like the team and payslip actions.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from typing import Optional

# "change / update / upload / add my profile photo (picture, pic, avatar)".
# The model sometimes answered from the tool description without calling it, so
# the button never appeared; the endpoint also checks the message itself.
_PHOTO_REQUEST = re.compile(
    r"\b(change|update|upload|add|set|replace|new|put)s?\b.*\b(photo|picture|pic|avatar|dp|display\s*picture)s?\b"
    r"|\b(photo|picture|pic|avatar)s?\b.*\b(change|update|upload|replace)\b",
    re.IGNORECASE,
)


def wants_photo_upload(message: str) -> bool:
    """Whether the user asks to add or change their own profile photo."""
    text = message or ""
    return bool(_PHOTO_REQUEST.search(text)) and not re.search(
        r"\b(his|her|their)\b|'s\s+(photo|picture|pic)", text, re.IGNORECASE
    )

_box: ContextVar[Optional[dict]] = ContextVar("profile_photo_action", default=None)


def clear_photo_action() -> None:
    _box.set({"value": False})


def record_photo_action() -> None:
    box = _box.get()
    if box is None:
        box = {"value": False}
        _box.set(box)
    box["value"] = True


def take_photo_action() -> bool:
    box = _box.get()
    if box is None:
        return False
    value = bool(box.get("value"))
    box["value"] = False
    return value
