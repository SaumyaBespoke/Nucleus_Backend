"""Allow only the configured payslip recipient to use the assistant."""

import os

from fastapi import HTTPException


def authorize_payslip_user(user) -> None:
    """Deny everyone when the allowlist is missing or the signed-in email differs.

    The caller must pass the user record already resolved by the Nucleus
    authentication flow. The JWT email is not compared on its own.
    """
    allowed = os.getenv("PAYSLIP_ALLOWED_EMAIL", "").strip()
    actual = str(getattr(user, "emailID", "") or "").strip()
    if not allowed or not actual or actual.casefold() != allowed.casefold():
        raise HTTPException(status_code=403, detail="Access denied")
