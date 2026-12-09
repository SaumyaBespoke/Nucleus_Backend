"""Credit earned leave for completed months from the go-live month, then exit (manual/cron use).

The production scheduler runs this as its ``accrual`` job. Months before
LEAVE_ACCRUAL_START_PERIOD (YYYY-MM, the go-live month) are never credited, and the
command refuses to run without it, so it cannot back-credit earlier months. A month
already decided is not credited again. Importing the module does not open a database and
does not credit leave. The FastAPI process does not start this worker.
"""

from services.leave.commands import main


def run() -> None:
    """Credit completed months from LEAVE_ACCRUAL_START_PERIOD on ``DATABASE_URL``."""
    from workers.scheduler import accrual_start_period

    start = accrual_start_period()
    if start is None:
        raise SystemExit("LEAVE_ACCRUAL_START_PERIOD (YYYY-MM, the go-live month) is not set; nothing credited")
    main(["accrue-due", "--from-period", start.isoformat()])


if __name__ == "__main__":
    run()
