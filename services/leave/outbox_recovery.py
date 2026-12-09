"""Return stuck ``processing`` outbox events to ``pending`` (scheduled recovery).

The outbox worker commits a claim (``processing``) before delivering. If the process
stops between the two commits, the event stays ``processing`` until an operator runs
``requeue-outbox``. This module does the same automatically, but only for events that
are clearly abandoned:

* status ``processing`` and claimed (``last_attempt_at``) longer ago than ``stale_after``;
* not locked by a delivery in progress (``FOR UPDATE SKIP LOCKED``);
* fewer attempts than the configured maximum, so retry limits still apply. Events at
  the limit are left for an operator and reported as ``at_limit``.

``failed`` events are never requeued here: they have used up their retries. Each event
is requeued through the existing ``requeue_outbox`` in its own transaction. Delivery is
safe to repeat: notifications are unique per event and recipient, and no email sender
is configured.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.leave_notification import nc_leave_outbox
from services.leave.outbox_service import _retry_limits, requeue_outbox


@dataclass(frozen=True)
class RecoveryResult:
    requeued: tuple[uuid.UUID, ...]
    at_limit: int


def _now(value: datetime | None) -> datetime:
    moment = value or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return moment


def _stale_candidates(session: Session, cutoff: datetime, limit: int) -> list[uuid.UUID]:
    return list(
        session.scalars(
            select(nc_leave_outbox.outbox_id)
            .where(
                nc_leave_outbox.status == "processing",
                nc_leave_outbox.last_attempt_at.is_not(None),
                nc_leave_outbox.last_attempt_at < cutoff,
            )
            .order_by(nc_leave_outbox.last_attempt_at, nc_leave_outbox.outbox_id)
            .limit(limit)
        ).all()
    )


def _requeue_if_still_stale(session: Session, outbox_id: uuid.UUID, cutoff: datetime) -> str:
    """Lock the row without waiting and requeue it if it is still abandoned."""

    maximum, _backoff = _retry_limits(session)
    row = session.scalars(
        select(nc_leave_outbox)
        .where(nc_leave_outbox.outbox_id == outbox_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        return "busy"  # locked by an active delivery (or gone)
    if row.status != "processing" or row.last_attempt_at is None or row.last_attempt_at >= cutoff:
        return "changed"
    if maximum is not None and row.attempt_count >= maximum:
        return "at_limit"
    requeue_outbox(session, outbox_id)
    return "requeued"


def recover_stale_outbox(
    session_factory: Callable[[], Session],
    *,
    stale_after: timedelta,
    limit: int,
    now: datetime | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> RecoveryResult:
    """Requeue up to ``limit`` abandoned ``processing`` events, one transaction each."""

    if stale_after <= timedelta(0):
        raise ValueError("stale_after must be positive")
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    cutoff = _now(now) - stale_after

    session = session_factory()
    try:
        candidates = _stale_candidates(session, cutoff, limit)
        session.rollback()
    finally:
        session.close()

    requeued: list[uuid.UUID] = []
    at_limit = 0
    for outbox_id in candidates:
        if should_stop():
            break
        session = session_factory()
        try:
            outcome = _requeue_if_still_stale(session, outbox_id, cutoff)
            if outcome == "requeued":
                session.commit()
                requeued.append(outbox_id)
            else:
                session.rollback()
                at_limit += outcome == "at_limit"
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    return RecoveryResult(requeued=tuple(requeued), at_limit=at_limit)
