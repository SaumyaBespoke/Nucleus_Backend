"""Exercise payroll registration on local PostgreSQL with simulated cloud storage."""

import argparse
import os
from hashlib import sha256
from secrets import randbelow
from uuid import uuid4

from dotenv import load_dotenv
from sqlalchemy.engine import make_url

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--local-nucleus", action="store_true",
    help="Use local nucleus with synthetic records inside a transaction that is rolled back",
)
args = parser.parse_args()
database_name = "nucleus" if args.local_nucleus else "nucleus_payroll_ingest_test"
if args.local_nucleus:
    load_dotenv()
database_url = os.environ.get("DATABASE_URL")
if not database_url:
    raise SystemExit(f"Set DATABASE_URL to the local {database_name} PostgreSQL database.")
url = make_url(database_url)
if (
    url.get_backend_name() != "postgresql"
    or url.host not in {"localhost", "127.0.0.1", "::1"}
    or url.database != database_name
    or url.query
):
    raise SystemExit(f"Set DATABASE_URL to the local {database_name} PostgreSQL database.")

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from database import SessionLocal, engine, get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.payroll.payslips import nc_payslip
from models.user import nc_user
from services.payroll.own_payslips import resolve_own_published_payslip
from services.payroll.payslip_documents import stored_ref_from_payslip
from services.payroll.storage.google_drive import GoogleDrivePayslipDocumentStore, GoogleDrivePayslipGateway
from services.payroll.storage.s3 import S3PayslipDocumentStore
from services.payroll.storage.types import PayslipDocumentStorageError

ROUTE = "/api/1.0/integrations/payroll/payslip-metadata"
TOKEN = "test-payroll-integration-token-at-least-32-characters"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def run_checks(sessions) -> tuple:
    with sessions.begin() as session:
        if session.scalar(select(func.current_database())) != database_name:
            raise SystemExit("Unexpected connected database.")
        people = [nc_user(firstName="Payroll", lastName=name) for name in ("Owner", "Other")]
        if args.local_nucleus:
            # PostgreSQL sequences do not roll back with the transaction.
            for person in people:
                person.user_code = 1_500_000_000 + randbelow(600_000_000)
        session.add_all(people)
        session.flush()
        employees = [nc_EmployeeDetails(user_id=person.user_id) for person in people]
        if args.local_nucleus:
            codes = set()
            while len(codes) < len(employees):
                codes.add(1_500_000_000 + randbelow(600_000_000))
            for employee, code in zip(employees, codes):
                employee.employee_code = code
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
        if args.local_nucleus:
            # The local run shares one PostgreSQL connection and sends requests sequentially.
            results = [client.post(ROUTE, headers=AUTH, json=payload) for _ in range(2)]
        else:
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

        with sessions() as session:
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

        drive_id = uuid4().hex
        drive_external_id = uuid4().hex
        drive_payload = {
            "employee_code": employee_code,
            "pay_period": "2026-11",
            "external_payslip_id": drive_external_id,
            "storage_provider": "google_drive",
            "drive_file_id": drive_id,
        }
        pdf = b"%PDF-1.7 synthetic content"
        checksum = sha256(pdf).hexdigest()
        drive = Mock()
        file_details = {
            "parents": ["month-folder"],
            "mimeType": "application/pdf",
            "capabilities": {"canDownload": True},
            "sha256Checksum": checksum,
            "size": str(len(pdf)),
            "properties": {
                "employee-code": str(employee_code),
                "pay-period": "2026-11",
                "external-payslip-id": drive_external_id,
            },
        }
        drive_folders = {
            "month-folder": {
                "name": "2026-11", "parents": ["employee-folder"],
                "mimeType": "application/vnd.google-apps.folder",
            },
            "employee-folder": {
                "name": str(employee_code), "parents": ["test-payroll-folder"],
                "mimeType": "application/vnd.google-apps.folder",
            },
        }
        metadata_by_id = {drive_id: file_details, **drive_folders}
        drive.files.return_value.get.side_effect = lambda *, fileId, **_: Mock(
            execute=Mock(return_value=metadata_by_id[fileId])
        )
        gateway = GoogleDrivePayslipGateway(drive)
        with patch.dict(os.environ, {"PAYSLIP_GOOGLE_DRIVE_FOLDER_ID": "test-payroll-folder"}), patch(
            "endpoints.payroll.payslip_metadata.drive_gateway_from_environment", return_value=gateway,
        ):
            for folder_id, invalid in (
                ("month-folder", {"name": "2026-10"}),
                ("employee-folder", {"name": str(other_code)}),
                ("employee-folder", {"parents": ["other-root"]}),
            ):
                original = metadata_by_id[folder_id]
                metadata_by_id[folder_id] = {**original, **invalid}
                assert client.post(ROUTE, headers=AUTH, json=drive_payload).status_code == 422
                metadata_by_id[folder_id] = original
            metadata_by_id[drive_id] = {**file_details, "parents": ["test-payroll-folder"]}
            assert client.post(ROUTE, headers=AUTH, json=drive_payload).status_code == 422
            metadata_by_id[drive_id] = {**file_details, "properties": {}}
            assert client.post(ROUTE, headers=AUTH, json=drive_payload).status_code == 422
            metadata_by_id[drive_id] = file_details
            registered = client.post(ROUTE, headers=AUTH, json=drive_payload)
            assert registered.status_code == 201, registered.text
            retry = client.post(ROUTE, headers=AUTH, json=drive_payload)
            assert retry.status_code == 200 and retry.json()["payslip_code"] == registered.json()["payslip_code"]
            assert client.post(ROUTE, headers=AUTH, json={
                **drive_payload, "employee_code": other_code, "external_payslip_id": uuid4().hex,
            }).status_code == 409
            with sessions() as session:
                row = resolve_own_published_payslip(session, owner, pay_period="2026-11")
                ref = stored_ref_from_payslip(row)
                assert ref is not None and ref.drive_file_id == drive_id and ref.drive_sha256 == checksum
                storage = GoogleDrivePayslipDocumentStore(gateway)
                with patch.object(gateway, "_download", return_value=pdf):
                    assert storage.resolve(ref, filename="synthetic.pdf").content == pdf
                with patch.object(gateway, "_download", return_value=b"%PDF-1.7 replaced"):
                    try:
                        storage.resolve(ref, filename="synthetic.pdf")
                    except PayslipDocumentStorageError:
                        pass
                    else:
                        raise AssertionError("A replaced Drive file could be downloaded")
                try:
                    resolve_own_published_payslip(session, other, payslip_code=row.payslip_code)
                except HTTPException as exc:
                    assert exc.status_code == 404
                else:
                    raise AssertionError("A different employee could resolve the Drive payslip")

    print("Passed: S3 and Drive registration, authentication, validation, retries, ownership, and file integrity")
    return owner, other


def main() -> None:
    if not args.local_nucleus:
        run_checks(SessionLocal)
        return

    with engine.connect() as connection:
        transaction = connection.begin()
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")

        def test_db():
            with sessions() as session:
                yield session

        app.dependency_overrides[get_db] = test_db
        try:
            test_users = run_checks(sessions)
        finally:
            app.dependency_overrides.pop(get_db)
            transaction.rollback()

    with SessionLocal() as session:
        for model, owner_column in (
            (nc_user, nc_user.user_id),
            (nc_EmployeeDetails, nc_EmployeeDetails.user_id),
            (nc_payslip, nc_payslip.job_code),
        ):
            assert session.scalar(
                select(func.count()).select_from(model).where(owner_column.in_(test_users))
            ) == 0, f"Synthetic rows remain in {model.__tablename__}"
    print("Local nucleus transaction rolled back. No synthetic employee or payslip records remain.")


if __name__ == "__main__":
    main()
