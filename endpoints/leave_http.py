"""Shared authentication and transaction boundary for leave routes.

The authenticated ``member_id`` is the only actor. A route calls one service
function, commits when it returns, and rolls back when a mapped service or
identity error is raised. ``accessLevel`` is not read here.
"""

import uuid

from fastapi import HTTPException
from sqlalchemy.orm import Session

from services.leave.adjustment_service import AdjustmentError
from services.leave.balance_service import BalanceError
from services.leave.decision_service import DecisionError
from services.leave.encashment_service import EncashmentError
from services.leave.identity import IdentityError
from services.notifications import NotificationError
from services.leave.policy_document_service import PolicyDocumentError
from services.leave.policy_service import PolicyError
from services.leave.report_service import ReportError
from services.leave.request_service import RequestError

_SERVICE_ERRORS = (
    RequestError,
    DecisionError,
    PolicyError,
    PolicyDocumentError,
    AdjustmentError,
    ReportError,
    NotificationError,
    IdentityError,
    BalanceError,
    EncashmentError,
)


def actor_id(current_user: dict) -> uuid.UUID:
    """Return the login id from the verified token."""

    raw = current_user.get("member_id") if isinstance(current_user, dict) else None
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError, AttributeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid user") from exc


def invoke(session: Session, operation):
    """Run ``operation`` in a savepoint and commit when it returns.

    A mapped error rolls the savepoint back and becomes an HTTP error. The
    session commit then persists a successful operation. ``get_db`` closes
    the session afterwards, which rolls back a request that did not commit.
    """

    try:
        with session.begin_nested():
            result = operation()
    except _SERVICE_ERRORS as exc:
        raise HTTPException(
            status_code=getattr(exc, "status_code", 422),
            detail=str(exc),
        ) from exc
    try:
        session.commit()
    except Exception:
        session.rollback()
        raise
    return result
