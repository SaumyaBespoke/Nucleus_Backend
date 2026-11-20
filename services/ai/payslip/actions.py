"""Request-scoped payslip view/download actions for the unified assistant.

Intent tools resolve an owned published payslip and record a structured
action the chat response can return to the client. This does not open a
file; the authenticated document endpoints do that.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional
from uuid import UUID

_box: ContextVar[Optional["PayslipAction"]] = ContextVar("payslip_action", default=None)


@dataclass(frozen=True)
class PayslipAction:
    intent: str
    payslip_code: UUID
    pay_period: Optional[str]
    has_document: bool


def clear_payslip_action() -> None:
    _box.set(None)


def record_payslip_action(action: PayslipAction) -> None:
    _box.set(action)


def take_payslip_action() -> Optional[PayslipAction]:
    action = _box.get()
    _box.set(None)
    return action
