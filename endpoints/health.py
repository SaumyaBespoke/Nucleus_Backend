"""Liveness and readiness for load balancers and orchestrators (H-08).

GET /healthz  The process is up. No dependencies are checked, so a database
              outage never makes the orchestrator restart a healthy process.
GET /readyz   Ready to serve: the database answers ``SELECT 1`` within a few
              seconds. 503 otherwise. No error detail is returned; it is logged.

Both are outside /api/1.0, need no login and are not rate limited.
"""

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

import database

logger = logging.getLogger("nucleus.health")
router = APIRouter()
READINESS_STATEMENT_TIMEOUT_MS = 3000


@router.get("/healthz", include_in_schema=False)
def healthz():
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False)
def readyz():
    try:
        with database.engine.connect() as connection:
            if connection.dialect.name == "postgresql":
                # Bound the check so a stuck database cannot hang the probe.
                connection.execute(text(f"SET LOCAL statement_timeout = {READINESS_STATEMENT_TIMEOUT_MS}"))
            connection.execute(text("SELECT 1"))
    except Exception:
        logger.warning("readiness check failed: database unavailable", exc_info=True)
        return JSONResponse(status_code=503, content={"status": "unavailable", "checks": {"database": "unavailable"}})
    return {"status": "ready", "checks": {"database": "ok"}}
