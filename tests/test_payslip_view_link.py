"""View payslip link: the authenticated backend route for Drive, a short-lived link for S3."""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from services.payroll.payslip_documents import payslip_view_url
from services.ai.routing_hints import ALL_HOLIDAYS_HINT, UPCOMING_HOLIDAYS_HINT, self_service_routing_hint


def _payslip(**kw):
    base = dict(
        payslip_storage_provider=None,
        payslip_drive_file_id=None,
        payslip_s3_object_key=None,
        payslip_file_path=None,
        pay_period="2026-11",
        payslip_code="7b0c6f1e-0000-4000-8000-000000000001",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_drive_payslips_view_through_the_authenticated_backend_route_not_drive():
    row = _payslip(payslip_storage_provider="google_drive", payslip_drive_file_id="abc123")
    url = payslip_view_url(row)
    assert url == "/api/1.0/viewPayslip?payslip_code=7b0c6f1e-0000-4000-8000-000000000001"
    assert "drive.google.com" not in url and "abc123" not in url


def test_s3_payslips_get_a_short_lived_presigned_link(monkeypatch):
    monkeypatch.setenv("PAYSLIP_S3_BUCKET", "private-payslips")
    monkeypatch.setenv("PAYSLIP_S3_REGION", "ap-south-1")
    monkeypatch.setenv("PAYSLIP_VIEW_URL_SECONDS", "600")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDTEST")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    url = payslip_view_url(_payslip(payslip_storage_provider="s3", payslip_s3_object_key="emp/2026-11.pdf"))
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert "private-payslips" in parsed.netloc + parsed.path and "emp/2026-11.pdf" in parsed.path
    assert query["X-Amz-Expires"] == ["600"]
    assert query["response-content-type"] == ["application/pdf"]
    assert query["response-content-disposition"][0].startswith("inline")


def test_no_link_without_a_cloud_file_or_bucket(monkeypatch):
    monkeypatch.delenv("PAYSLIP_S3_BUCKET", raising=False)
    assert payslip_view_url(_payslip()) is None
    assert payslip_view_url(_payslip(payslip_storage_provider="s3", payslip_s3_object_key="k.pdf")) is None


def test_show_the_holidays_lists_the_whole_year_but_left_lists_upcoming():
    assert self_service_routing_hint("show the holidays") == ALL_HOLIDAYS_HINT
    assert self_service_routing_hint("What are the company holidays this year?") == ALL_HOLIDAYS_HINT
    assert self_service_routing_hint("What holidays are left this year?") == UPCOMING_HOLIDAYS_HINT
    assert self_service_routing_hint("Add a holiday on 31 Dec") != ALL_HOLIDAYS_HINT
