"""Phase 4.1: production startup validation and API documentation settings.

Unit tests call app_settings with explicit environments. The startup tests run the
real application in a child process with APP_ENV=production, because the checks run
when main.py is imported.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import app_settings
from app_settings import ConfigurationError, cors_origins, docs_enabled, fastapi_docs_options, validate_settings

ROOT = Path(__file__).resolve().parents[1]
STRONG = "k2Vq9xL1mN4pR7sT0uW3yZ6aB8cD5eF2gH1jK4lM7nP0"  # 46 bytes, random-looking, not a placeholder
GOOD = {"APP_ENV": "production", "JWT_SECRET": STRONG, "CORS_ALLOW_ORIGINS": "https://hr.example.com",
        "FILE_STORAGE_ROOT": "/var/lib/nucleus/files"}


def _problems(**overrides):
    env = {**GOOD, **overrides}
    env = {k: v for k, v in env.items() if v is not None}
    with pytest.raises(ConfigurationError) as raised:
        validate_settings(env)
    return str(raised.value)


# --- JWT_SECRET ----------------------------------------------------------------------


def test_production_rejects_a_missing_jwt_secret():
    assert "JWT_SECRET is not set" in _problems(JWT_SECRET=None)
    assert "JWT_SECRET is not set" in _problems(JWT_SECRET="   ")


def test_production_rejects_a_short_jwt_secret():
    message = _problems(JWT_SECRET="x" * 31)
    assert "shorter than 32 bytes" in message
    validate_settings({**GOOD, "JWT_SECRET": "Zq8" + "x" * 29})  # exactly 32 bytes is accepted


@pytest.mark.parametrize("secret", [
    "replace-with-a-random-secret",            # the .env.example value
    "your-secret-key-change-in-production",    # the old DEPLOYMENT.md value
    "REPLACE-WITH-A-RANDOM-SECRET",
    "changeme-changeme-changeme-changeme-1234",
    "placeholder-placeholder-placeholder-abcd",
])
def test_production_rejects_placeholder_secrets(secret):
    message = _problems(JWT_SECRET=secret)
    assert "placeholder" in message
    assert secret not in message  # the value is never echoed


def test_errors_never_contain_the_secret_and_list_every_problem():
    message = _problems(JWT_SECRET="short-secret-value", CORS_ALLOW_ORIGINS="http://localhost:3000")
    assert "short-secret-value" not in message
    assert "JWT_SECRET" in message and "CORS_ALLOW_ORIGINS" in message


# --- CORS_ALLOW_ORIGINS ----------------------------------------------------------------


@pytest.mark.parametrize("origins", [
    "http://localhost:3000",
    "http://localhost:3000,http://127.0.0.1:3000",
    "http://[::1]:3000",
])
def test_production_rejects_localhost_only_cors(origins):
    assert "only localhost" in _problems(CORS_ALLOW_ORIGINS=origins)


def test_production_requires_cors_origins_explicitly():
    assert "must list the production frontend origin" in _problems(CORS_ALLOW_ORIGINS=None)
    assert "must list the production frontend origin" in _problems(CORS_ALLOW_ORIGINS=" , ")


@pytest.mark.parametrize("origin, reason", [
    ("*", "wildcard"),
    ("hr.example.com", "http:// or https://"),
    ("ftp://hr.example.com", "http:// or https://"),
    ("https://hr.example.com/app", "no path"),
    ("https://hr.example.com?x=1", "no path"),
    ("https://user:pw@hr.example.com", "credentials"),
    ("https://hr.example.com:99999", "invalid port"),
    ("https://", "no host"),
])
def test_production_rejects_malformed_origins(origin, reason):
    assert reason in _problems(CORS_ALLOW_ORIGINS=origin)


@pytest.mark.parametrize("origins, expected", [
    ("https://hr.example.com", ["https://hr.example.com"]),
    ("https://hr.example.com/, https://admin.example.com:8443",
     ["https://hr.example.com", "https://admin.example.com:8443"]),
    ("https://hr.example.com,http://localhost:3000", ["https://hr.example.com", "http://localhost:3000"]),
])
def test_production_accepts_valid_origins(origins, expected):
    env = {**GOOD, "CORS_ALLOW_ORIGINS": origins}
    validate_settings(env)
    assert cors_origins(env) == expected


@pytest.mark.parametrize("value, reason", [
    (None, "FILE_STORAGE_ROOT must be set"),
    ("  ", "FILE_STORAGE_ROOT must be set"),
    ("uploads", "absolute path"),
    ("./data/files", "absolute path"),
])
def test_production_requires_an_absolute_file_storage_root(value, reason):
    assert reason in _problems(FILE_STORAGE_ROOT=value)


@pytest.mark.parametrize("value", ["/var/lib/nucleus/files", r"D:\nucleus\files"])
def test_production_accepts_an_absolute_file_storage_root(value):
    validate_settings({**GOOD, "FILE_STORAGE_ROOT": value})


@pytest.mark.parametrize("value", ["2", "4", "0", "auto"])
def test_production_requires_a_single_worker(value):
    assert "WEB_CONCURRENCY must be 1" in _problems(WEB_CONCURRENCY=value)


@pytest.mark.parametrize("value", ["*", "172.18.0.5, *"])
def test_production_refuses_trusting_every_forwarding_address(value):
    assert "FORWARDED_ALLOW_IPS" in _problems(FORWARDED_ALLOW_IPS=value)


def test_production_accepts_one_worker_and_a_named_proxy():
    validate_settings({**GOOD, "WEB_CONCURRENCY": "1", "FORWARDED_ALLOW_IPS": "172.18.0.5"})
    validate_settings({**GOOD, "WEB_CONCURRENCY": " ", "FORWARDED_ALLOW_IPS": "127.0.0.1"})


def test_unknown_app_env_is_refused():
    with pytest.raises(ConfigurationError, match="APP_ENV must be one of"):
        validate_settings({"APP_ENV": "prod"})


# --- development stays as it was ----------------------------------------------------------


@pytest.mark.parametrize("env", [{}, {"APP_ENV": "development"}, {"APP_ENV": " Development "}])
def test_development_keeps_existing_defaults(env):
    validate_settings({**env, "JWT_SECRET": "replace-with-a-random-secret"})  # no production checks
    assert cors_origins(env) == ["http://localhost:3000", "http://127.0.0.1:3000"]
    assert docs_enabled(env) is True and fastapi_docs_options(env) == {}


def test_development_still_honours_a_custom_cors_list():
    assert cors_origins({"CORS_ALLOW_ORIGINS": "http://localhost:3001"}) == ["http://localhost:3001"]


# --- API documentation --------------------------------------------------------------------


def test_docs_are_off_by_default_in_production_and_configurable():
    assert docs_enabled(GOOD) is False
    assert fastapi_docs_options(GOOD) == {"docs_url": None, "redoc_url": None, "openapi_url": None}
    assert docs_enabled({**GOOD, "API_DOCS_ENABLED": "true"}) is True
    assert docs_enabled({"API_DOCS_ENABLED": "false"}) is False  # development can turn them off too


# --- real startup in a child process ---------------------------------------------------------

_PROBE = textwrap.dedent("""
    import json, sys
    sys.path.insert(0, ".")
    from fastapi.testclient import TestClient
    import main
    with TestClient(main.app) as client:
        preflight = lambda origin: client.options(
            "/api/1.0/getPayslip",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        ).headers.get("access-control-allow-origin")
        print(json.dumps({
            "docs": client.get("/docs").status_code,
            "redoc": client.get("/redoc").status_code,
            "openapi": client.get("/openapi.json").status_code,
            "healthz": client.get("/healthz").status_code,
            "protected": client.get("/api/1.0/getPayslip").status_code,
            "prod_origin": preflight("https://hr.example.com"),
            "local_origin": preflight("http://localhost:3000"),
        }))
""")


def _start(extra_env):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("APP_ENV", "API_DOCS", "CORS_ALLOW", "FILE_STORAGE_ROOT", "WEB_CONCURRENCY",
                                "FORWARDED_ALLOW_IPS"))}
    env.update(extra_env)
    return subprocess.run([sys.executable, "-c", _PROBE], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=120)


def test_production_startup_refuses_unsafe_settings_without_printing_secrets():
    secret = "replace-with-a-random-secret"
    result = _start({"APP_ENV": "production", "JWT_SECRET": secret, "CORS_ALLOW_ORIGINS": "http://localhost:3000"})
    assert result.returncode != 0
    assert "Refusing to start with APP_ENV=production" in result.stderr
    assert "JWT_SECRET is a placeholder" in result.stderr and "only localhost" in result.stderr
    assert secret not in result.stderr + result.stdout


def test_production_startup_with_safe_settings_hides_docs_and_keeps_routes(tmp_path):
    import json

    result = _start({**GOOD, "FILE_STORAGE_ROOT": str(tmp_path / "files")})
    assert result.returncode == 0, result.stderr[-2000:]
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    assert (seen["docs"], seen["redoc"], seen["openapi"]) == (404, 404, 404)
    assert seen["healthz"] == 200
    assert seen["protected"] in (401, 403)  # application routes are still mounted
    assert seen["prod_origin"] == "https://hr.example.com"
    assert seen["local_origin"] is None


def test_health_endpoints_stay_available_in_development():
    from fastapi.testclient import TestClient

    from main import app

    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/docs").status_code == 200  # development keeps the docs
