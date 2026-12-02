"""Request-scoped team list for the chat's team cards (QA #20).

When list_my_team runs, the members are returned with the reply as structured
data so the chat shows a clean list of people instead of a wall of text.
Uses a request-local mutable container (tools may run in a copied context).
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Optional

_box: ContextVar[Optional[dict[str, Any]]] = ContextVar("team_members", default=None)


def clear_team_members() -> None:
    _box.set({"value": None})


def record_team_members(value: dict[str, Any]) -> None:
    box = _box.get()
    if box is None:
        box = {"value": None}
        _box.set(box)
    box["value"] = value


def take_team_members() -> Optional[dict[str, Any]]:
    box = _box.get()
    if box is None:
        return None
    value = box.get("value")
    box["value"] = None
    return value


# --- Team leave balances for the chat's balances table (QA #26) -----------------

_balances_box: ContextVar[Optional[dict[str, Any]]] = ContextVar("team_leave_balances", default=None)


def clear_team_balances() -> None:
    _balances_box.set({"value": None})


def record_team_balances(value: dict[str, Any]) -> None:
    box = _balances_box.get()
    if box is None:
        box = {"value": None}
        _balances_box.set(box)
    box["value"] = value


def take_team_balances() -> Optional[dict[str, Any]]:
    box = _balances_box.get()
    if box is None:
        return None
    value = box.get("value")
    box["value"] = None
    return value
