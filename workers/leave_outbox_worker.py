"""Process committed leave outbox events, one database transaction each.

Claiming commits before delivery. A crash after the claim leaves the row
``processing`` for ``requeue-outbox``. A delivery failure commits retry
state and does not reopen the leave transaction that created the event.

The caller passes a session factory. This module does not read
``DATABASE_URL``.
"""

from datetime import datetime

from services.leave.outbox_service import (
    EmailSender,
    OutboxOutcome,
    claim_next,
    deliver_claimed,
)


def run(
    session_factory,
    *,
    now: datetime | None = None,
    limit: int | None = None,
    email_sender: EmailSender | None = None,
) -> tuple[OutboxOutcome, ...]:
    """Claim and deliver due events until none remain or ``limit`` is reached.

    Each event uses two commits: the claim, then the delivery. The factory
    is called for each of those transactions and the session is closed.
    """

    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit must be a positive integer")
    outcomes: list[OutboxOutcome] = []
    while limit is None or len(outcomes) < limit:
        session = session_factory()
        try:
            outbox_id = claim_next(session, now=now)
            if outbox_id is None:
                session.rollback()
                return tuple(outcomes)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

        session = session_factory()
        try:
            outcomes.append(
                deliver_claimed(
                    session,
                    outbox_id,
                    now=now,
                    email_sender=email_sender,
                )
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    return tuple(outcomes)
