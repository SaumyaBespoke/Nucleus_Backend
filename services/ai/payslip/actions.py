"""Request-scoped payslip view/download actions for the unified assistant.

The availability tool resolves an owned published payslip and records a structured
action the chat response can return to the client. This does not open a
file; the authenticated document endpoints do that.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional
from uuid import UUID

_box: ContextVar[Optional[dict]] = ContextVar("payslip_action", default=None)


@dataclass(frozen=True)
class PayslipAction:
    intent: str
    payslip_code: UUID
    pay_period: Optional[str]
    has_document: bool
    view_url: Optional[str] = None


def clear_payslip_action() -> None:
    # A fresh mutable container is created for each assistant request.
    _box.set({"value": None})


def record_payslip_action(action: PayslipAction) -> None:
    # LangChain may run tools in a copied context, where a plain ContextVar.set()
    # never reaches the request that builds the response (so no buttons were
    # sent). Mutating the request-local container stays visible to the parent,
    # the same approach as services/ai/leave/hr_report_actions.py.
    box = _box.get()
    if box is None:
        box = {"value": None}
        _box.set(box)
    box["value"] = action


def take_payslip_action() -> Optional[PayslipAction]:
    box = _box.get()
    if box is None:
        return None
    action = box["value"]
    box["value"] = None
    return action
