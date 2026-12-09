"""Employee authorization and private storage through the production API."""

import io
import itertools
from unittest.mock import Mock

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber
from fastapi.testclient import TestClient
from sqlalchemy import text

from database import get_db
from main import app
from models.payroll.payslips import nc_payslip
from models.user import nc_user
from schemas.ai.assistant import PayslipActionResponse
from security import EMPLOYEE, ORGANIZATION_ADMIN, PAYROLL_ADMIN, create_jwt_token
from services.ai.payslip.actions import clear_payslip_action, take_payslip_action
from services.ai.payslip.availability import payslip_tools

_CODES = itertools.count(750000)
_PDF = b"%PDF-1.7 fixture"


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    nc_payslip.__table__.create(postgres_db.connection(), checkfirst=True)
    return postgres_db


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _user(session, level: int) -> nc_user:
    code = next(_CODES)
    user = nc_user(
        user_code=code,
        accessLevel=level,
        emailID=f"mask-{code}@example.com",
        password="unused",
        firstName="Mask",
        lastName=str(code),
        status=1,
        deleted=False,
    )
    session.add(user)
    session.flush()
    return user


def _auth(user: nc_user) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt_token(str(user.emailID), str(user.user_id))}"}



@pytest.mark.parametrize("provider", ["google_drive", "s3"])
def test_owner_can_list_view_and_download_with_no_admin_bypass(db, client, monkeypatch, provider):
    owner = _user(db, EMPLOYEE)
    row = nc_payslip(
        job_code=owner.user_id,
        pay_period="2098-02",
        lifecycle_status="published",
        payslip_storage_provider=provider,
        payslip_drive_file_id="drive-fixture" if provider == "google_drive" else None,
        payslip_s3_object_key="fixture/file.pdf" if provider == "s3" else None,
    )
    local = nc_payslip(
        job_code=owner.user_id,
        pay_period="2098-01",
        lifecycle_status="published",
        payslip_storage_provider="local",
        payslip_file_path="payslips/output/legacy.pdf",
    )
    db.add_all([row, local])
    db.flush()
    params = {"payslip_code": str(row.payslip_code)}
    gateway = Mock()
    gateway.download_pdf.return_value = _PDF
    gateway.file_exists.return_value = True
    monkeypatch.setattr("services.payroll.storage.drive_gateway_from_environment", lambda **_: gateway)
    monkeypatch.setenv("PAYSLIP_S3_BUCKET", "private-fixture")
    aws = boto3.client("s3", region_name="us-east-1", aws_access_key_id="testing", aws_secret_access_key="testing")
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: aws)
    with Stubber(aws) as stubber:
        if provider == "s3":
            for _ in range(2):
                stubber.add_response(
                    "get_object",
                    {"Body": StreamingBody(io.BytesIO(_PDF), len(_PDF))},
                    {"Bucket": "private-fixture", "Key": "fixture/file.pdf"},
                )
        listed = client.get("/api/1.0/getPayslip", headers=_auth(owner))
        assert listed.status_code == 200, listed.text
        rows = listed.json()["payslips"]
        view_url = rows[0].pop("view_url")
        assert rows == [{"payslip_code": str(row.payslip_code), "pay_period": "2098-02", "has_document": True}]
        # Drive: View goes through the authenticated backend route, never a Drive URL.
        # S3: a short-lived pre-signed link.
        backend_view = f"/api/1.0/viewPayslip?payslip_code={row.payslip_code}"
        assert view_url == backend_view if provider == "google_drive" else (
            "private-fixture" in view_url and "fixture/file.pdf" in view_url
        )
        link = client.get("/api/1.0/payslipViewLink", params=params, headers=_auth(owner))
        assert link.status_code == 200
        assert link.json()["view_url"] == backend_view if provider == "google_drive" else (
            link.json()["view_url"].startswith("https://")
        )
        for path, disposition in [("viewPayslip", "inline"), ("downloadFile", "attachment")]:
            response = client.get(f"/api/1.0/{path}", params=params, headers=_auth(owner))
            assert response.status_code == 200, response.text
            assert response.content == _PDF
            assert response.headers["content-disposition"].startswith(disposition)
            assert "no-store" in response.headers["cache-control"]

        for path in ["viewPayslip", "downloadFile"]:
            hidden = client.get(
                f"/api/1.0/{path}", params={"payslip_code": str(local.payslip_code)}, headers=_auth(owner)
            )
            assert hidden.status_code == 404

        for level in [EMPLOYEE, PAYROLL_ADMIN, ORGANIZATION_ADMIN]:
            other = _user(db, level)
            assert client.get("/api/1.0/getPayslip", headers=_auth(other)).json()["total"] == 0
            for path in ["viewPayslip", "downloadFile", "payslipViewLink"]:
                denied = client.get(f"/api/1.0/{path}", params=params, headers=_auth(other))
                assert denied.status_code == 404, denied.text
        stubber.assert_no_pending_responses()

    clear_payslip_action()
    tool = next(t for t in payslip_tools({"member_id": owner.user_id}, db) if t.name == "check_my_payslip")
    with Stubber(aws) as stubber:
        if provider == "s3":
            stubber.add_response("head_object", {}, {"Bucket": "private-fixture", "Key": "fixture/file.pdf"})
        assert tool.invoke({"pay_period": "2098-02"}) == {
            "pay_period": "2098-02",
            "month": "February 2098",
            "available": True,
        }
        stubber.assert_no_pending_responses()
    assert PayslipActionResponse(**vars(take_payslip_action())).payslip_code == row.payslip_code
    assert tool.invoke({"pay_period": "2098-01"}) == {
        "pay_period": "2098-01",
        "available": False,
        "message": "No payslip is available for January 2098.",
    }
    assert take_payslip_action() is None


def test_retired_payroll_routes_are_absent():
    paths = app.openapi()["paths"]
    for route in (
        "getPayslipDetail", "downloadAdminPayslip", "getPayrollRuns", "getMyAnnualTax",
        "orchestration/payroll", "reviewPayslip", "publishPayslip", "calculatePayrollRun",
    ):
        assert f"/api/1.0/{route}" not in paths
