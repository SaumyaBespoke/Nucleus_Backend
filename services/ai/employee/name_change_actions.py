"""Request-scoped structured name-change data for assistant responses."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Optional

_box: ContextVar[Optional[dict[str, Any]]] = ContextVar(
    "hr_name_change_requests", default=None
)

_SAFE_NAME_CHANGE_FIELDS = (
    "request_id",
    "status",
    "proposed_full_name",
    "proposed_first_name",
    "proposed_middle_name",
    "proposed_last_name",
    "current_first_name",
    "current_last_name",
    "employee_note",
    "decision_note",
    "requested_at",
)


def clear_name_change_requests() -> None:
    _box.set({"value": None})


def record_name_change_requests(value: dict[str, Any]) -> None:
    if isinstance(value, dict):
        requests = value.get("requests")
        if isinstance(requests, list):
            value = {
                "requests": [
                    {
                        key: row[key]
                        for key in _SAFE_NAME_CHANGE_FIELDS
                        if key in row
                    }
                    for row in requests
                    if isinstance(row, dict)
                ],
            }

    # Keep the request-local container visible across copied tool contexts.
    box = _box.get()
    if box is None:
        box = {"value": None}
        _box.set(box)
    box["value"] = value


def take_name_change_requests() -> Optional[dict[str, Any]]:
    box = _box.get()
    if box is None:
        return None

    value = box.get("value")
    box["value"] = None
    return value