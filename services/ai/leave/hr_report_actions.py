"""Request-scoped structured HR leave report data for assistant responses."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Optional

_box: ContextVar[Optional[dict[str, Any]]] = ContextVar(
    "hr_leave_requests", default=None
)

_SAFE_HR_LEAVE_ROW_FIELDS = (
    "leave_request_code",
    "employee_name",
    "employee_code",
    "type_code",
    "start_date",
    "end_date",
    "total_quantity",
    "reason",
    "status",
    "routed_to",
    "is_hr_exception",
)


def clear_hr_leave_requests() -> None:
    # A fresh mutable container is created for each assistant request.
    _box.set({"value": None})


def record_hr_leave_requests(value: dict[str, Any]) -> None:
    # Only approved public fields may cross into the assistant response.
    if isinstance(value, dict):
        rows = value.get("rows")
        if isinstance(rows, list):
            value = {
                "rows": [
                    {
                        key: row[key]
                        for key in _SAFE_HR_LEAVE_ROW_FIELDS
                        if key in row
                    }
                    if isinstance(row, dict)
                    else row
                    for row in rows
                ],
                "truncated": value.get("truncated", False),
            }

    # LangChain may execute tools in a copied context. Mutating this
    # request-local container remains visible to the parent context.
    box = _box.get()
    if box is None:
        box = {"value": None}
        _box.set(box)
    box["value"] = value

def take_hr_leave_requests() -> Optional[dict[str, Any]]:
    box = _box.get()
    if box is None:
        return None

    value = box.get("value")
    box["value"] = None
    return value
