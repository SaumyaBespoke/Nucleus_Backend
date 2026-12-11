"""Exercise payroll registration on a migrated, disposable PostgreSQL test database."""

import os
from uuid import uuid4

from sqlalchemy.engine import make_url

database_url = os.environ.get("DATABASE_URL")
if not database_url:
    raise SystemExit("Set DATABASE_URL to the disposable PostgreSQL test database.")
url = make_url(database_url)
if url.host not in {"localhost", "127.0.0.1", "::1"} or url.database != "nucleus_payroll_ingest_test":
    raise SystemExit("Set DATABASE_URL to a disposable local nucleus_payroll_ingest_test database.")

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from database import SessionLocal
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.payroll.payslips import nc_payslip
from models.user import nc_user
from services.payroll.own_payslips import resolve_own_published_payslip
from services.payroll.payslip_documents import stored_ref_from_payslip
from services.payroll.storage.s3 import S3PayslipDocumentStore

ROUTE = "/api/1.0/integrations/payroll/payslip-metadata"
TOKEN = "test-payroll-integration-token-at-least-32-characters"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def main() -> None:
    with SessionLocal.begin() as session:
        if session.scalar(select(func.current_database())) != "nucleus_payroll_ingest_test":
            raise SystemExit("Unexpected connected database.")
        people = [nc_user(firstName="Payroll", lastName=name) for name in ("Owner", "Other")]
        session.add_all(people)
        session.flush()
        employees = [nc_EmployeeDetails(user_id=person.user_id) for person in people]
        session.add_all(employees)
        session.flush()
        employee_code, other_code = (employee.employee_code for employee in employees)
        owner, other = (person.user_id for person in people)

    external_id = uuid4().hex
    payload = {
        "employee_code": employee_code,
        "pay_period": "2026-12",
        "external_payslip_id": external_id,
        "s3_version_id": "synthetic-version",
    }
    key = f"payslips/{employee_code}/2026-12/{external_id}.pdf"
    expected_head = {
        "VersionId": "synthetic-version",
        "ContentType": "application/pdf",
        "ContentLength": 120,
        "Metadata": {
            "employee-code": str(employee_code),
            "pay-period": "2026-12",
            "external-payslip-id": external_id,
        },
    }

    with TestClient(app) as client, patch.dict(os.environ, {
        "PAYROLL_PAYSLIP_INGEST_TOKEN": TOKEN,
        "PAYSLIP_S3_BUCKET": "synthetic-test-bucket",
    }), patch("boto3.client") as client_factory:
        s3 = client_factory.return_value
        s3.head_object.return_value = {**expected_head, "Metadata": {
            **expected_head["Metadata"], "employee-code": str(other_code),
        }}
        assert client.post(ROUTE, json=payload).status_code == 401
        assert client.post(ROUTE, headers=AUTH, json={**payload, "employee_code": 2147483647}).status_code == 404
        assert client.post(ROUTE, headers=AUTH, json={**payload, "pay_period": "2026-13"}).status_code == 422
        assert client.post(ROUTE, headers=AUTH, json={**payload, "s3_version_id": "null"}).status_code == 422
        assert client.post(ROUTE, headers=AUTH, json=payload).status_code == 422
        s3.head_object.return_value = expected_head
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: client.post(ROUTE, headers=AUTH, json=payload), range(2)))
        assert sorted(response.status_code for response in results) == [200, 201], [
            (response.status_code, response.text) for response in results
        ]
        assert results[0].json()["payslip_code"] == results[1].json()["payslip_code"]
        assert client.post(ROUTE, headers=AUTH, json={**payload, "employee_code": other_code}).status_code == 409
        assert client.post(ROUTE, headers=AUTH, json={**payload, "s3_version_id": "different"}).status_code == 409
        assert client.post(ROUTE, headers=AUTH, json={**payload, "external_payslip_id": uuid4().hex}).status_code == 409
        s3.head_object.assert_called_with(Bucket="synthetic-test-bucket", Key=key, VersionId="synthetic-version")

        with SessionLocal() as session:
            assert session.scalar(select(func.count()).select_from(nc_payslip).where(
                nc_payslip.external_payslip_id == external_id
            )) == 1
            row = resolve_own_published_payslip(session, owner, pay_period="2026-12")
            ref = stored_ref_from_payslip(row)
            assert ref is not None and ref.s3_object_key == key and ref.s3_version_id == "synthetic-version"
            S3PayslipDocumentStore().view_url(ref, filename="synthetic.pdf")
            assert s3.generate_presigned_url.call_args.kwargs["Params"]["VersionId"] == ref.s3_version_id
            try:
                resolve_own_published_payslip(session, other, payslip_code=row.payslip_code)
            except HTTPException as exc:
                assert exc.status_code == 404
            else:
                raise AssertionError("A different employee could resolve the payslip")

    print("Passed: authentication, validation, concurrent retries, conflicts, ownership, and S3 version pinning")


if __name__ == "__main__":
    main()
