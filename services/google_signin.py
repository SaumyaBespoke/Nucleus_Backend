"""Google sign-in for existing Nucleus accounts (audit H-12).

The frontend (NextAuth, server side) receives Google's signed ID token from Google's token
endpoint and sends only that token here. This module:

* verifies the token's signature against Google's published keys, its expiry, its issuer
  (``accounts.google.com``) and its audience (one of GOOGLE_OAUTH_CLIENT_IDS, the OAuth web
  client ids configured for Nucleus); nothing the browser says about the user is used;
* requires ``email_verified``;
* optionally restricts the Google Workspace domain (GOOGLE_OAUTH_ALLOWED_DOMAINS, the ``hd``
  claim) to the company's own domains;
* maps the verified email to exactly one existing, active (not deleted) Nucleus login. No
  account is ever created; an unknown, ambiguous or inactive account is refused with one
  generic message so the answer does not reveal which emails exist.

The role and permissions are those of the Nucleus account (the same JWT as password login);
Google profile data is never used for authorization. With no client id configured, Google
sign-in is refused (fail closed).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
REFUSED = "This Google account cannot sign in to Nucleus. Use your Nucleus email address or ask HR."


class GoogleSignInRefused(Exception):
    """The token or the account is not acceptable. The message is safe to show."""

    def __init__(self, detail: str = REFUSED, *, reason: str = "refused", status_code: int = 401):
        super().__init__(detail)
        self.detail = detail
        self.reason = reason              # for server logs only
        self.status_code = status_code


@dataclass(frozen=True)
class GoogleIdentity:
    subject: str
    email: str
    hosted_domain: str | None


def _csv(name: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in os.getenv(name, "").split(",") if part.strip())


def client_ids() -> tuple[str, ...]:
    return _csv("GOOGLE_OAUTH_CLIENT_IDS")


def allowed_domains() -> tuple[str, ...]:
    return tuple(domain.lower() for domain in _csv("GOOGLE_OAUTH_ALLOWED_DOMAINS"))


def _google_claims(token: str, audience: list[str]) -> dict:
    """Signature, expiry and audience check with google-auth (fetches Google's public keys)."""
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    return id_token.verify_token(
        token, google_requests.Request(), audience=audience, clock_skew_in_seconds=10
    )


def verify_google_id_token(
    token: str, *, decode: Callable[[str, list[str]], dict] | None = None
) -> GoogleIdentity:
    audience = list(client_ids())
    if not audience:
        raise GoogleSignInRefused(
            "Google sign-in is not configured.", reason="GOOGLE_OAUTH_CLIENT_IDS not set", status_code=503
        )
    try:
        claims = (decode or _google_claims)(token, audience)
    except Exception as exc:  # invalid signature, expired, wrong audience, malformed, keys unavailable
        raise GoogleSignInRefused(reason=f"token rejected: {type(exc).__name__}") from exc
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise GoogleSignInRefused(reason="wrong issuer")
    if claims.get("aud") not in audience:
        raise GoogleSignInRefused(reason="wrong audience")
    if claims.get("email_verified") not in (True, "true"):
        raise GoogleSignInRefused(reason="email not verified")
    email = str(claims.get("email") or "").strip().lower()
    subject = str(claims.get("sub") or "").strip()
    if not email or "@" not in email or not subject:
        raise GoogleSignInRefused(reason="email or subject missing")
    hosted = str(claims.get("hd") or "").strip().lower() or None
    domains = allowed_domains()
    if domains and hosted not in domains:
        raise GoogleSignInRefused(reason="domain not allowed")
    return GoogleIdentity(subject=subject, email=email, hosted_domain=hosted)


def matching_account(session: Session, identity: GoogleIdentity):
    """The one active Nucleus login for this verified email; refused if none or ambiguous."""
    from models.user import nc_user
    from security import account_is_active

    rows = session.scalars(
        select(nc_user).where(func.lower(func.trim(nc_user.emailID)) == identity.email)
    ).all()
    active = [row for row in rows if account_is_active(row)]
    if len(active) != 1:
        raise GoogleSignInRefused(reason="no account" if not active else "several active accounts")
    return active[0]
