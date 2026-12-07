"""Request-scoped "Upload photo" action for the chat (QA tracker #32).

The assistant cannot receive files itself. When the user asks to add or change
their profile photo, the offer tool records this action and the chat shows an
"Upload photo" button that uploads straight to /uploadProfilePhoto for the
signed-in user. Uses a request-local mutable container (tools may run in a
copied context), like the team and payslip actions.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Optional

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
