"""Shared test safeguards.

Phase 1 does not open a database connection. Later phases that set
``TEST_DATABASE_URL`` must not point it at the ``nucleus`` database.
"""

import os
from urllib.parse import urlparse

import pytest


def database_name(url: str) -> str:
    """Return the database name from a SQLAlchemy or libpq URL."""
    return urlparse(url).path.lstrip("/").split("/")[0]


@pytest.fixture(scope="session", autouse=True)
def refuse_nucleus_database() -> None:
    """Stop the session when the disposable test database is ``nucleus``."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        return
    if database_name(url) == "nucleus":
        pytest.fail(
            "TEST_DATABASE_URL must not target the nucleus database",
            pytrace=False,
        )
