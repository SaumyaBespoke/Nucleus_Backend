"""Periodically drain committed leave notification outbox events."""

import logging
import os
import time

from database import SessionLocal, engine

# Register models referenced by the leave ORM foreign keys.
import models.user  # noqa: F401
import models.employeeDetails  # noqa: F401
import models.leaves  # noqa: F401

from workers.leave_outbox_worker import run

logging.basicConfig(
    level=os.getenv("LEAVE_OUTBOX_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("leave_outbox_scheduler")

POLL_SECONDS = float(os.getenv("LEAVE_OUTBOX_POLL_SECONDS", "15"))
BATCH_LIMIT = int(os.getenv("LEAVE_OUTBOX_BATCH_LIMIT", "100"))


def main() -> None:
    if POLL_SECONDS <= 0:
        raise ValueError("LEAVE_OUTBOX_POLL_SECONDS must be positive")
    if BATCH_LIMIT < 1:
        raise ValueError("LEAVE_OUTBOX_BATCH_LIMIT must be positive")

    logger.info(
        "Leave outbox scheduler started: poll=%s seconds, batch_limit=%s",
        POLL_SECONDS,
        BATCH_LIMIT,
    )

    try:
        while True:
            processed = 0
            stopped_status = None

            try:
                for _ in range(BATCH_LIMIT):
                    outcomes = run(SessionLocal, limit=1)

                    if not outcomes:
                        break

                    outcome = outcomes[0]

                    if outcome.status == "processed":
                        processed += 1
                        continue

                    stopped_status = outcome.status
                    logger.warning(
                        "Outbox cycle stopped after status=%s, attempts=%s, error=%s",
                        outcome.status,
                        outcome.attempt_count,
                        outcome.last_error,
                    )
                    break

                if processed or stopped_status:
                    logger.info(
                        "Outbox cycle: processed=%s stopped_status=%s",
                        processed,
                        stopped_status,
                    )

            except Exception:
                logger.exception("Unexpected error during outbox processing")

            time.sleep(POLL_SECONDS)

    except KeyboardInterrupt:
        logger.info("Leave outbox scheduler stopping")

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
