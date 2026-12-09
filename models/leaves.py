"""Register the leave tables for Alembic.

This module defines no table. The authoritative mappings are
``leave_policy``, ``leave_balance``, ``leave_request``, ``leave_ledger``,
and ``leave_notification``. Importing this module registers those fourteen
tables on ``Base.metadata``.
"""

from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_encashment import nc_leave_accrual_assessment, nc_leave_encashment
from models.leave_ledger import nc_leave_allocation, nc_leave_transaction
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy_document import (
    nc_leave_policy_document,
    nc_leave_policy_sync_history,
)
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import (
    nc_leave_cancellation,
    nc_leave_cancellation_day,
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)

__all__ = (
    "nc_company_holiday",
    "nc_leave_accrual_assessment",
    "nc_leave_encashment",
    "nc_leave_allocation",
    "nc_leave_balance",
    "nc_leave_balance_bucket",
    "nc_leave_cancellation",
    "nc_leave_cancellation_day",
    "nc_leave_outbox",
    "nc_leave_policy",
    "nc_leave_request",
    "nc_leave_request_action",
    "nc_leave_request_day",
    "nc_leave_transaction",
    "nc_leave_type",
    "nc_notification",
    "nc_leave_policy_document",
    "nc_leave_policy_sync_history",
)
