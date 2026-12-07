"""Payslip salary masking, enforced in backend responses.

* The payslip list is always masked, even for the owner.
* The owner's detail view returns real figures.
* The owner downloads their own PDF; nobody else can through the employee route.
* Payroll Admins see real figures only for unpublished payslips in the
  review queue, and cannot download a published payslip that is not theirs.

Runs on nucleus_alembic_scratch through the shared ``postgres_db`` fixture.
"""

import itertools
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi import Response
from fastapi.testclient import TestClient
from sqlalchemy import text

from database import get_db
from main import app
from models.compensationDetails import nc_CompensationDetails
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday
from models.payroll.audit import nc_payroll_audit_event
from models.payroll.notifications import nc_payroll_notification
from models.payroll.payslip_lines import nc_payslip_line
from models.payroll.payslips import nc_payslip
from models.payroll.runs import nc_payroll_run
from models.user import nc_user
from security import EMPLOYEE, HR_ADMIN, ORGANIZATION_ADMIN, PAYROLL_ADMIN, RECRUITER, create_jwt_token
from services.payroll.masking import MASKED_AMOUNT, mask_payslip_summary

_CODES = itertools.count(750000)
_PERIODS = itertools.count(1)


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (
        nc_company_holiday,
        nc_leave_outbox,
        nc_notification,
        nc_CompensationDetails,
        nc_payroll_run,
        nc_payslip,
        nc_payslip_line,
        nc_payroll_audit_event,
        nc_payroll_notification,
    ):
        model.__table__.create(connection, checkfirst=True)
    return postgres_db


@pytest.fixture
def served(monkeypatch):
    """Record which payslip a PDF route would serve, without touching storage."""
    calls = []

    def _serve(payslip, **_kwargs):
        calls.append(payslip.payslip_code)
        return Response(content=b"%PDF-1.4 test", media_type="application/pdf")

    monkeypatch.setattr("endpoints.payroll.employee_payslips.serve_payslip_pdf", _serve)
    monkeypatch.setattr("endpoints.payroll.employee_payslips.payslip_has_document", lambda _p: True)
    monkeypatch.setattr("endpoints.payroll.admin_payslip_queue.serve_payslip_pdf", _serve)
    return calls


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


def _run(session, creator) -> nc_payroll_run:
    run = nc_payroll_run(
        pay_period=f"2091-{next(_PERIODS) % 12 + 1:02d}",
        lifecycle_status="preparing",
        created_by=creator.user_id,
    )
    session.add(run)
    session.flush()
    return run


def _payslip(session, run, owner, status: str) -> nc_payslip:
    now = datetime.now(timezone.utc)
    payslip = nc_payslip(
        job_code=owner.user_id,
        payslip_name=f"payslip_{run.pay_period}.pdf",
        payroll_run_code=run.payroll_run_code,
        pay_period=run.pay_period,
        gross_earnings=Decimal("98765.43"),
        total_deductions=Decimal("12345.67"),
        net_pay=Decimal("86419.76"),
        lifecycle_status=status,
        version=1,
        published_at=now if status == "published" else None,
        created_at=now,
    )
    session.add(payslip)
    session.flush()
    return payslip


def _no_real_figures(payload) -> bool:
    body = str(payload)
    return not any(figure in body for figure in ("98765", "12345", "86419"))


# --- Unit ---------------------------------------------------------------------


def test_mask_payslip_summary_masks_every_amount():
    masked = mask_payslip_summary(
        {"payslip_code": "x", "gross_earnings": "1.00", "total_deductions": "0.50", "net_pay": None}
    )
    assert masked["gross_earnings"] == MASKED_AMOUNT
    assert masked["total_deductions"] == MASKED_AMOUNT
    assert masked["net_pay"] is None
    assert masked["amounts_masked"] is True
    assert masked["payslip_code"] == "x"


# --- Employee routes ------------------------------------------------------------


def test_owner_list_is_masked(client, db):
    admin = _user(db, PAYROLL_ADMIN)
    owner = _user(db, EMPLOYEE)
    _payslip(db, _run(db, admin), owner, "published")
    response = client.get("/api/1.0/getPayslip", headers=_auth(owner))
    assert response.status_code == 200, response.text
    rows = response.json()["payslips"]
    assert len(rows) == 1
    assert rows[0]["net_pay"] == MASKED_AMOUNT
    assert rows[0]["gross_earnings"] == MASKED_AMOUNT
    assert rows[0]["amounts_masked"] is True
    assert _no_real_figures(response.json())


@pytest.mark.parametrize("level", [EMPLOYEE, HR_ADMIN, RECRUITER])
def test_owner_detail_is_masked_for_employee_manager_and_hr(client, db, level):
    admin = _user(db, PAYROLL_ADMIN)
    owner = _user(db, level)
    payslip = _payslip(db, _run(db, admin), owner, "published")
    response = client.get(
        "/api/1.0/getPayslipDetail",
        params={"payslip_code": str(payslip.payslip_code)},
        headers=_auth(owner),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["net_pay"] == MASKED_AMOUNT
    assert body["amounts_masked"] is True
    assert _no_real_figures(body)


@pytest.mark.parametrize("level", [PAYROLL_ADMIN, ORGANIZATION_ADMIN])
def test_owner_detail_shows_real_figures_for_payroll_and_super_admin(client, db, level):
    admin = _user(db, PAYROLL_ADMIN)
    owner = _user(db, level)
    payslip = _payslip(db, _run(db, admin), owner, "published")
    response = client.get(
        "/api/1.0/getPayslipDetail",
        params={"payslip_code": str(payslip.payslip_code)},
        headers=_auth(owner),
    )
    assert response.status_code == 200, response.text
    assert response.json()["net_pay"] == "86419.76"
    assert response.json()["gross_earnings"] == "98765.43"


def test_other_employee_cannot_read_or_download_someone_elses_payslip(client, db, served):
    admin = _user(db, PAYROLL_ADMIN)
    owner = _user(db, EMPLOYEE)
    other = _user(db, EMPLOYEE)
    payslip = _payslip(db, _run(db, admin), owner, "published")
    detail = client.get(
        "/api/1.0/getPayslipDetail",
        params={"payslip_code": str(payslip.payslip_code)},
        headers=_auth(other),
    )
    assert detail.status_code == 404
    assert _no_real_figures(detail.json())
    listing = client.get("/api/1.0/getPayslip", headers=_auth(other))
    assert listing.json()["payslips"] == []
    download = client.get(
        "/api/1.0/downloadFile", params={"payslip_code": str(payslip.payslip_code)}, headers=_auth(other)
    )
    assert download.status_code == 404
    assert served == []


def test_owner_downloads_their_own_pdf(client, db, served):
    admin = _user(db, PAYROLL_ADMIN)
    owner = _user(db, EMPLOYEE)
    payslip = _payslip(db, _run(db, admin), owner, "published")
    response = client.get(
        "/api/1.0/downloadFile", params={"payslip_code": str(payslip.payslip_code)}, headers=_auth(owner)
    )
    assert response.status_code == 200
    assert served == [payslip.payslip_code]


# --- Payroll Admin review queue -------------------------------------------------


def test_admin_queue_shows_real_figures_only_while_unpublished(client, db):
    admin = _user(db, PAYROLL_ADMIN)
    run = _run(db, admin)
    draft_owner, reviewed_owner, published_owner = (_user(db, EMPLOYEE) for _ in range(3))
    draft = _payslip(db, run, draft_owner, "draft")
    reviewed = _payslip(db, run, reviewed_owner, "reviewed")
    published = _payslip(db, run, published_owner, "published")
    response = client.get(
        "/api/1.0/getAdminPayslips",
        params={"payroll_run_code": str(run.payroll_run_code)},
        headers=_auth(admin),
    )
    assert response.status_code == 200, response.text
    rows = {row["payslip_code"]: row for row in response.json()["payslips"]}
    for unpublished in (draft, reviewed):
        row = rows[str(unpublished.payslip_code)]
        assert row["net_pay"] == "86419.76"
        assert row["amounts_masked"] is False
    row = rows[str(published.payslip_code)]
    assert row["net_pay"] == MASKED_AMOUNT
    assert row["gross_earnings"] == MASKED_AMOUNT
    assert row["amounts_masked"] is True


def test_admin_downloads_unpublished_but_not_published_payslips(client, db, served):
    admin = _user(db, PAYROLL_ADMIN)
    run = _run(db, admin)
    draft = _payslip(db, run, _user(db, EMPLOYEE), "draft")
    rejected = _payslip(db, run, _user(db, EMPLOYEE), "rejected")
    published = _payslip(db, run, _user(db, EMPLOYEE), "published")
    for unpublished in (draft, rejected):
        response = client.get(
            "/api/1.0/downloadAdminPayslip",
            params={"payslip_code": str(unpublished.payslip_code)},
            headers=_auth(admin),
        )
        assert response.status_code == 200
    response = client.get(
        "/api/1.0/downloadAdminPayslip",
        params={"payslip_code": str(published.payslip_code)},
        headers=_auth(admin),
    )
    assert response.status_code == 403
    assert served == [draft.payslip_code, rejected.payslip_code]


def test_admin_may_download_their_own_published_payslip(client, db, served):
    admin = _user(db, PAYROLL_ADMIN)
    own = _payslip(db, _run(db, admin), admin, "published")
    response = client.get(
        "/api/1.0/downloadAdminPayslip",
        params={"payslip_code": str(own.payslip_code)},
        headers=_auth(admin),
    )
    assert response.status_code == 200
    assert served == [own.payslip_code]


@pytest.mark.parametrize("level", [EMPLOYEE, HR_ADMIN, RECRUITER])
def test_non_payroll_roles_cannot_open_the_admin_queue(client, db, served, level):
    admin = _user(db, PAYROLL_ADMIN)
    run = _run(db, admin)
    draft = _payslip(db, run, _user(db, EMPLOYEE), "draft")
    actor = _user(db, level)
    queue = client.get(
        "/api/1.0/getAdminPayslips",
        params={"payroll_run_code": str(run.payroll_run_code)},
        headers=_auth(actor),
    )
    assert queue.status_code == 403
    download = client.get(
        "/api/1.0/downloadAdminPayslip",
        params={"payslip_code": str(draft.payslip_code)},
        headers=_auth(actor),
    )
    assert download.status_code == 403
    assert served == []


# --- Super Admin payslip generation page --------------------------------------


def test_super_admin_review_queue_follows_the_same_masking_rule(client, db):
    payroll = _user(db, PAYROLL_ADMIN)
    run = _run(db, payroll)
    draft = _payslip(db, run, _user(db, EMPLOYEE), "draft")
    published = _payslip(db, run, _user(db, EMPLOYEE), "published")
    super_admin = _user(db, ORGANIZATION_ADMIN)
    response = client.get(
        "/api/1.0/getAdminPayslips",
        params={"payroll_run_code": str(run.payroll_run_code)},
        headers=_auth(super_admin),
    )
    assert response.status_code == 200, response.text
    rows = {row["payslip_code"]: row for row in response.json()["payslips"]}
    assert rows[str(draft.payslip_code)]["net_pay"] == "86419.76"
    assert rows[str(published.payslip_code)]["net_pay"] == MASKED_AMOUNT


def test_generation_page_shows_real_figures_only_while_unpublished(client, db):
    payroll = _user(db, PAYROLL_ADMIN)
    run = _run(db, payroll)
    draft = _payslip(db, run, _user(db, EMPLOYEE), "draft")
    published = _payslip(db, run, _user(db, EMPLOYEE), "published")
    super_admin = _user(db, ORGANIZATION_ADMIN)
    response = client.get(
        "/api/1.0/orchestration/payroll",
        params={"payroll_run_code": str(run.payroll_run_code)},
        headers=_auth(super_admin),
    )
    assert response.status_code == 200, response.text
    rows = {row["payslip_code"]: row for row in response.json()["payslips"]}
    assert str(rows[str(draft.payslip_code)]["net_pay"]) in ("86419.76", "86419.7600")
    assert rows[str(draft.payslip_code)]["amounts_masked"] is False
    hidden = rows[str(published.payslip_code)]
    assert hidden["amounts_masked"] is True
    for field in ("gross_earnings", "total_deductions", "net_pay"):
        assert hidden[field] == MASKED_AMOUNT
    assert "86419" not in str(hidden)


@pytest.mark.parametrize("level", [EMPLOYEE, HR_ADMIN, RECRUITER])
def test_only_super_and_payroll_admins_open_the_generation_page(client, db, level):
    actor = _user(db, level)
    snapshot = client.get("/api/1.0/orchestration/payroll", headers=_auth(actor))
    assert snapshot.status_code == 403
    generate = client.post("/api/1.0/orchestration/payroll/generate", json={"pay_period": "2091-05"}, headers=_auth(actor))
    assert generate.status_code == 403


@pytest.mark.parametrize("level", [ORGANIZATION_ADMIN, PAYROLL_ADMIN])
def test_super_and_payroll_admins_open_the_generation_page(client, db, level):
    actor = _user(db, level)
    snapshot = client.get("/api/1.0/orchestration/payroll", headers=_auth(actor))
    assert snapshot.status_code == 200, snapshot.text
