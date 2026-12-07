"""Critical sign-in fixes: no passwordless login by default, no default JWT secret."""

import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import security
from main import app


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


def test_email_only_login_is_off_by_default(client, monkeypatch):
    monkeypatch.delenv(security.EMAIL_ONLY_LOGIN_ENV, raising=False)
    response = client.post("/api/1.0/user", json={"member_email": "anyone@nucleus.example.com"})
    assert response.status_code == 403
    assert "access_token" not in response.text


@pytest.mark.parametrize("value, expected", [("true", True), ("1", True), ("yes", True), ("false", False), ("", False)])
def test_email_only_login_flag(monkeypatch, value, expected):
    monkeypatch.setenv(security.EMAIL_ONLY_LOGIN_ENV, value)
    assert security.email_only_login_allowed() is expected


def test_the_api_refuses_to_start_without_a_jwt_secret(tmp_path):
    code = (
        "import os, sys; sys.path.insert(0, os.getcwd()); "
        "os.environ['DATABASE_URL']='postgresql://x:y@127.0.0.1:1/none'; os.environ.pop('JWT_SECRET', None); "
        "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; import database"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode != 0
    assert "JWT_SECRET is not configured" in result.stderr
