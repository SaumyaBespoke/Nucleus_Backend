"""Catch up earned-leave accrual through the last completed month, then exit.

Run this from cron or Windows Task Scheduler after a month has ended.
Each run credits every eligible month from 1 January 2026 through the
month before today. A month already credited is left unchanged. Importing
the module does not open a database and does not credit leave. The
FastAPI process does not start this worker.
"""

from services.leave.commands import main


def run() -> None:
    """Catch up accrual through the previous completed month on ``DATABASE_URL``."""

    main(["accrue-due"])


if __name__ == "__main__":
    run()
