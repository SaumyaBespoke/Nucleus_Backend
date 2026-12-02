"""Request-scoped manager approval rows for the chat's approval cards (QA #16).

Whenever list_leave_approvals runs, however the manager worded the question,
its rows are returned with the reply as structured data, so the chat shows the
same approval cards every time instead of depending on the exact wording.

LangChain may run tools in a copied context, so a request-local mutable
container is used (same approach as hr_report_actions.py).
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Optional

_box: ContextVar[Optional[dict[str, Any]]] = ContextVar("manager_leave_approvals", default=None)


def clear_manager_leave_approvals() -> None:
    _box.set({"value": None})


def record_manager_leave_approvals(value: dict[str, Any]) -> None:
    box = _box.get()
    if box is None:
        box = {"value": None}
        _box.set(box)
    box["value"] = value


def take_manager_leave_approvals() -> Optional[dict[str, Any]]:
    box = _box.get()
    if box is None:
        return None
    value = box.get("value")
    box["value"] = None
    return value
