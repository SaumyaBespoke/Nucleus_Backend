"""Periodically drain committed leave notification outbox events (outbox job only).

Kept for compatibility: ``python -m workers.leave_outbox_scheduler`` now runs the
``outbox`` job of ``workers.scheduler``, with the same settings
(LEAVE_OUTBOX_POLL_SECONDS, LEAVE_OUTBOX_BATCH_LIMIT, LEAVE_OUTBOX_LOG_LEVEL) and the
scheduler's SIGINT/SIGTERM handling. Production runs ``python -m workers.scheduler``,
which includes this job; do not run both against one database.
"""

import sys

from workers.scheduler import main as scheduler_main


def main() -> None:
    sys.exit(scheduler_main(["run"], only=("outbox",)))


if __name__ == "__main__":
    main()
