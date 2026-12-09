"""Application environment and production safety checks (Phase 4.1).

APP_ENV selects the mode: ``development`` (default) or ``production``. Local
development keeps today's behaviour. With ``APP_ENV=production`` the API refuses
to start until the settings that protect it are set safely; every problem is
listed by setting name, never by value.

Production checks:

* JWT_SECRET: set, at least 32 bytes, and not a known placeholder.
* CORS_ALLOW_ORIGINS: set explicitly; every entry is an absolute http(s) origin
  (scheme and host, optional port, nothing else; no "*"); not only localhost.
* FILE_STORAGE_ROOT: set to an absolute path (the persistent upload volume).
* WEB_CONCURRENCY: unset or 1 (rate limits are kept in memory per process).
* FORWARDED_ALLOW_IPS: not "*" (forwarded client addresses are trusted only from
  the reverse proxy).

API documentation (/docs, /redoc, /openapi.json) follows API_DOCS_ENABLED:
on by default in development, off by default in production.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()

PRODUCTION = "production"
DEVELOPMENT = "development"
KNOWN_ENVIRONMENTS = (DEVELOPMENT, PRODUCTION)
DEFAULT_DEV_CORS_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000"
MIN_JWT_SECRET_BYTES = 32
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}

# Example values that appear in this repository's docs and common templates.
PLACEHOLDER_SECRETS = {
    "replace-with-a-random-secret",
    "your-secret-key-change-in-production",
    "changeme",
    "change-me",
    "secret",
    "jwt-secret",
    "your-secret",
    "your-secret-key",
}
PLACEHOLDER_MARKERS = ("replace-with", "change-me", "changeme", "change-in-production", "your-secret", "placeholder")


class ConfigurationError(RuntimeError):
    """The application is not safely configured for its APP_ENV."""


def _env(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def app_env(environ: Mapping[str, str] | None = None) -> str:
    return (_env(environ).get("APP_ENV") or DEVELOPMENT).strip().lower()


def is_production(environ: Mapping[str, str] | None = None) -> bool:
    return app_env(environ) == PRODUCTION


def cors_origins(environ: Mapping[str, str] | None = None) -> list[str]:
    """CORS_ALLOW_ORIGINS (comma separated). Development falls back to the local frontend."""
    env = _env(environ)
    raw = env.get("CORS_ALLOW_ORIGINS")
    if raw is None or not raw.strip():
        raw = "" if is_production(env) else DEFAULT_DEV_CORS_ORIGINS
    return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]


def _origin_problem(origin: str) -> str | None:
    if origin == "*":
        return "a wildcard (*) is not allowed"
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https"):
        return "must start with http:// or https://"
    if not parts.hostname:
        return "has no host name"
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        return "must be only scheme, host and optional port (no path, query or credentials)"
    try:
        parts.port  # noqa: B018 - raises on an invalid port
    except ValueError:
        return "has an invalid port"
    return None


def _is_placeholder(secret: str) -> bool:
    lowered = secret.strip().lower()
    return lowered in PLACEHOLDER_SECRETS or any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def production_problems(environ: Mapping[str, str] | None = None) -> list[str]:
    """Every reason the settings are unsafe for production. Names settings, never values."""
    env = _env(environ)
    problems: list[str] = []

    secret = (env.get("JWT_SECRET") or "").strip()
    if not secret:
        problems.append("JWT_SECRET is not set.")
    elif _is_placeholder(secret):
        problems.append("JWT_SECRET is a placeholder/example value; generate a new random secret.")
    elif len(secret.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
        problems.append(f"JWT_SECRET is shorter than {MIN_JWT_SECRET_BYTES} bytes.")

    raw_origins = env.get("CORS_ALLOW_ORIGINS")
    origins = cors_origins(env)
    if raw_origins is None or not origins:
        problems.append("CORS_ALLOW_ORIGINS must list the production frontend origin(s) explicitly.")
    else:
        for origin in origins:
            reason = _origin_problem(origin)
            if reason:
                problems.append(f"CORS_ALLOW_ORIGINS entry {origin!r} {reason}.")
        hosts = {urlsplit(origin).hostname for origin in origins}
        if hosts and hosts <= LOCAL_HOSTS:
            problems.append("CORS_ALLOW_ORIGINS lists only localhost origins; add the production frontend origin.")

    storage = (env.get("FILE_STORAGE_ROOT") or "").strip()
    if not storage:
        problems.append("FILE_STORAGE_ROOT must be set to the persistent upload directory.")
    elif not (PurePosixPath(storage).is_absolute() or PureWindowsPath(storage).is_absolute()):
        problems.append("FILE_STORAGE_ROOT must be an absolute path.")

    workers = (env.get("WEB_CONCURRENCY") or "").strip()
    if workers and workers != "1":
        problems.append("WEB_CONCURRENCY must be 1: rate limits are kept in memory per process.")

    trusted = [part.strip() for part in (env.get("FORWARDED_ALLOW_IPS") or "").split(",")]
    if "*" in trusted:
        problems.append("FORWARDED_ALLOW_IPS must list the reverse proxy address(es), not '*'.")
    return problems


def validate_settings(environ: Mapping[str, str] | None = None) -> None:
    """Raise ConfigurationError for an unknown APP_ENV or, in production, unsafe settings."""
    env = _env(environ)
    mode = app_env(env)
    if mode not in KNOWN_ENVIRONMENTS:
        raise ConfigurationError(f"APP_ENV must be one of {', '.join(KNOWN_ENVIRONMENTS)}.")
    if mode != PRODUCTION:
        return
    problems = production_problems(env)
    if problems:
        raise ConfigurationError(
            "Refusing to start with APP_ENV=production:\n- " + "\n- ".join(problems)
        )


def docs_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """API_DOCS_ENABLED; defaults to on in development and off in production."""
    env = _env(environ)
    raw = (env.get("API_DOCS_ENABLED") or "").strip().lower()
    if not raw:
        return not is_production(env)
    return raw in {"1", "true", "yes", "on"}


def fastapi_docs_options(environ: Mapping[str, str] | None = None) -> dict:
    """FastAPI() keyword arguments for the documentation routes."""
    if docs_enabled(environ):
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}
