"""Audit H-12: Google sign-in maps a verified Google identity to an existing Nucleus account.

Google's signature check (google-auth) is replaced by a stub that returns the token's claims,
so these tests exercise the rules Nucleus applies on top of it. One test runs the real
verifier against a forged token to show a tampered token is refused.
"""

import itertools

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import security
from database import get_db
from main import app
from models.user import nc_user
from services import google_signin
from services.google_signin import GoogleSignInRefused, verify_google_id_token

_CODES = itertools.count(480500)
CLIENT_ID = "nucleus-web.apps.googleusercontent.com"
TOKEN = "header.payload.signature-placeholder"


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_IDS", CLIENT_ID)
    monkeypatch.delenv("GOOGLE_OAUTH_ALLOWED_DOMAINS", raising=False)


def _claims(email="asha.rao@example.com", **overrides):
    claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "1093847",
              "email": email, "email_verified": True}
    claims.update(overrides)
    return claims


def _google_says(monkeypatch, claims):
    monkeypatch.setattr(google_signin, "_google_claims", lambda token, audience: claims)


# --- token rules -----------------------------------------------------------------------------------


def test_verified_identity_is_accepted_and_normalised(monkeypatch):
    _google_says(monkeypatch, _claims(email=" Asha.Rao@Example.com "))
    identity = verify_google_id_token(TOKEN)
    assert (identity.email, identity.subject) == ("asha.rao@example.com", "1093847")


@pytest.mark.parametrize("claims, reason", [
    (_claims(email_verified=False), "email not verified"),
    (_claims(email_verified="false"), "email not verified"),
    (_claims(iss="https://evil.example.com"), "wrong issuer"),
    (_claims(aud="someone-elses-client"), "wrong audience"),
    (_claims(email=""), "email or subject missing"),
])
def test_unacceptable_tokens_are_refused(monkeypatch, claims, reason):
    _google_says(monkeypatch, claims)
    with pytest.raises(GoogleSignInRefused) as refused:
        verify_google_id_token(TOKEN)
    assert refused.value.reason == reason and refused.value.detail == google_signin.REFUSED


def test_workspace_domain_restriction(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_ALLOWED_DOMAINS", "bespoketechnology.co")
    _google_says(monkeypatch, _claims(hd="gmail.example"))
    with pytest.raises(GoogleSignInRefused, match=""):
        verify_google_id_token(TOKEN)
    _google_says(monkeypatch, _claims(email="asha@bespoketechnology.co", hd="BespokeTechnology.co"))
    assert verify_google_id_token(TOKEN).hosted_domain == "bespoketechnology.co"


def test_not_configured_fails_closed(monkeypatch):
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_IDS")
    with pytest.raises(GoogleSignInRefused) as refused:
        verify_google_id_token(TOKEN)
    assert refused.value.status_code == 503


def test_a_forged_token_fails_real_signature_verification():
    # No stub: google-auth must reject a token that Google did not sign.
    forged = "eyJhbGciOiJSUzI1NiIsImtpZCI6ImZvcmdlZCJ9.eyJpc3MiOiJhY2NvdW50cy5nb29nbGUuY29tIn0.c2lnbmF0dXJl"
    with pytest.raises(GoogleSignInRefused):
        verify_google_id_token(forged)


# --- HTTP: mapping to the Nucleus account -------------------------------------------------------------


@pytest.fixture
def client(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"

    def _override():
        yield postgres_db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _account(db, *, email=None, level=security.EMPLOYEE, deleted=False, password="Correct-horse-1"):
    code = next(_CODES)
    row = nc_user(user_code=code, accessLevel=level, emailID=email or f"google.{code}@example.com",
                  firstName="Asha", lastName="Rao", status=1, deleted=deleted,
                  password=security.hash_password(password))
    db.add(row)
    db.commit()
    return row


def _google_login(client, **body):
    return client.post("/api/1.0/userlogin/google", json={"id_token": TOKEN, **body})


def test_verified_mapped_active_user_gets_the_nucleus_token_and_role(client, postgres_db, monkeypatch):
    account = _account(postgres_db, level=security.HR_ADMIN)
    _google_says(monkeypatch, _claims(email=account.emailID.upper()))
    response = _google_login(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["member_id"] == str(account.user_id)
    assert body["access"] == security.access_name(security.HR_ADMIN)      # from the Nucleus record
    # The backend token works on a protected route like a password-login token.
    me = client.get("/api/1.0/me/workspace", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200


@pytest.mark.parametrize("case", ["unknown", "deleted", "unverified", "ambiguous"])
def test_unacceptable_accounts_get_the_same_generic_refusal(client, postgres_db, monkeypatch, case):
    email = f"case.{next(_CODES)}@example.com"
    if case == "deleted":
        _account(postgres_db, email=email, deleted=True)
    if case == "unverified":
        _account(postgres_db, email=email)
    if case == "ambiguous":
        _account(postgres_db, email=email)
        _account(postgres_db, email=email.upper())
    _google_says(monkeypatch, _claims(email=email, email_verified=case != "unverified"))
    response = _google_login(client)
    assert response.status_code == 401
    assert google_signin.REFUSED in response.text          # identical for every case
    assert "access_token" not in response.text


def test_client_supplied_identity_or_role_is_rejected(client, postgres_db, monkeypatch):
    account = _account(postgres_db)
    _google_says(monkeypatch, _claims(email=account.emailID))
    for extra in ({"access": "admin"}, {"member_email": "boss@example.com"}, {"accessLevel": 3}):
        assert _google_login(client, **extra).status_code == 422
    assert _google_login(client).json()["access"] == security.access_name(security.EMPLOYEE)


def test_password_login_still_works(client, postgres_db):
    account = _account(postgres_db)
    ok = client.post("/api/1.0/userlogin", json={"member_email": account.emailID, "member_password": "Correct-horse-1"})
    assert ok.status_code == 200 and ok.json()["member_id"] == str(account.user_id)
    bad = client.post("/api/1.0/userlogin", json={"member_email": account.emailID, "member_password": "wrong-one-1"})
    assert bad.status_code == 401
