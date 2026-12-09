"""Generate demo payslip PDFs, store them in Google Drive, register them in nc_payslip.

Development only. This is document delivery for demo accounts, not payroll:
there are no payroll runs, salary calculations or compensation records. The
figures below are fixed dummy amounts; each PDF says it is a demo specimen.

Usage (from the repository root)::

    python -m scripts.seed_demo_payslips            # render, upload, register what is missing
    python -m scripts.seed_demo_payslips --check    # read-only: compare Drive and database
    python -m scripts.seed_demo_payslips --replace  # new version for periods whose file differs

Steps for each demo employee and period (2026-10, 2026-11):

1. Look up the login and employee record by demo email. A missing employee
   record is reported and skipped; no id or code is invented.
2. Drive: ``<PAYSLIP_GOOGLE_DRIVE_FOLDER_ID>/demo-nucleus_upt_be/<employee code>/
   PAYSLIP_<employee code>_<period>.pdf`` on the existing Shared Drive. An
   existing file with that name is reused, never uploaded twice. Files are not
   shared further: access stays with the Shared Drive's members.
3. PDFs are rendered only for files that are not in Drive yet, with
   ``scripts/demo_payslips/render.py`` (the retired Nucleus payslip template,
   marked DEMO). Rendering needs jinja2 + playwright, which this repository's
   environment does not have; the Python that runs it comes from
   ``DEMO_PAYSLIP_RENDER_PYTHON`` or defaults to the sibling
   ``nucleus-full-integration`` virtualenv.
4. Database, one transaction for all rows: an ``nc_payslip`` row per employee
   and period, ``lifecycle_status='published'``, ``version=1``, provider
   ``google_drive`` with the Drive file id, owner ``job_code = nc_user.user_id``
   (the column's legacy name), published by the demo HR Admin. An existing row
   with the same file id is left alone. A row with a different file is
   reported, and only superseded by a new version with ``--replace``. The
   database trigger ``notify_payslip_available`` then notifies each owner.

If an upload succeeds but the database transaction fails, nothing is deleted
from Drive: the uploaded file ids are printed for reconciliation and the next
run reuses those files.

Safety: refuses to run unless ``DATABASE_URL`` targets the nucleus_upt_be
development database (``localhost:5434/nucleus``).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from sqlalchemy import func, select

from database import SessionLocal
from models.employeeDetails import nc_EmployeeDetails
from models.jobDetails import nc_job_role
from models.payroll.payslips import nc_payslip
from models.user import nc_user
from scripts.seed_demo_users import check_target

import models.client  # noqa: F401  (nc_job_role foreign-key target)
import models.project  # noqa: F401  (nc_job_role foreign-key target)

ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "scripts" / "demo_payslips" / "render.py"
DEFAULT_RENDER_PYTHON = ROOT.parent / "nucleus-full-integration" / ".venv" / "Scripts" / "python.exe"
DEMO_FOLDER = "demo-nucleus_upt_be"
PDF = "application/pdf"
FOLDER_MIME = "application/vnd.google-apps.folder"
WRITE_SCOPE = "https://www.googleapis.com/auth/drive"
PERIODS = ("2026-10", "2026-11")
PUBLISHER_EMAIL = "hr.admin@nucleus-demo.example.com"
EMPLOYER = {"name": "Bespoke Technology Co", "address_lines": ["Bengaluru, Karnataka", "India"]}
MONEY = Decimal("0.01")


@dataclass(frozen=True)
class DemoPay:
    email: str
    department: str
    basic: int
    hra: int
    special: int
    tds: int


# Fixed monthly dummy amounts, identical for October and November.
DEMO_PAY = (
    DemoPay("hr.admin@nucleus-demo.example.com", "Human Resources", 60000, 30000, 42500, 21350),
    DemoPay("manager@nucleus-demo.example.com", "Engineering", 85000, 42500, 70000, 46800),
    DemoPay("ananya.rao@nucleus-demo.example.com", "Engineering", 45000, 22500, 30750, 9450),
    DemoPay("vikram.nair@nucleus-demo.example.com", "Quality Assurance", 38000, 19000, 24300, 6120),
    DemoPay("superadmin@nucleus-demo.example.com", "Operations", 110000, 55000, 90000, 66400),
)
PF_EMPLOYEE = 1800
PF_EMPLOYER = 1800
PROFESSIONAL_TAX = 200


def money(value) -> str:
    return f"₹{Decimal(value).quantize(MONEY, rounding=ROUND_HALF_UP):,.2f}"


def filename(employee_code: int, period: str, version: int = 1) -> str:
    suffix = "" if version == 1 else f"_v{version}"
    return f"PAYSLIP_{employee_code}_{period}{suffix}.pdf"


def period_dates(period: str) -> tuple[date, date]:
    year, month = map(int, period.split("-"))
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start, date.fromordinal(end.toordinal() - 1)


def payslip_context(pay: DemoPay, employee, designation: str, period: str) -> tuple[dict, dict]:
    """Template context and the totals it shows (totals are sums of the rows)."""
    start, end = period_dates(period)
    earnings = [("Basic", pay.basic), ("HRA", pay.hra), ("Special Allowance", pay.special), ("Bonus", 0)]
    deductions = [("PF (Employee)", PF_EMPLOYEE), ("Professional Tax", PROFESSIONAL_TAX), ("TDS", pay.tds)]
    gross = sum(amount for _, amount in earnings)
    total_deductions = sum(amount for _, amount in deductions)
    net = gross - total_deductions
    rows = lambda items: [{"label": label, "amount_formatted": money(amount)} for label, amount in items]
    context = {
        "employer": EMPLOYER,
        "employee": {
            "full_name": employee.full_name,
            "employee_code": employee.employee_code,
            "department": pay.department,
            "designation": designation,
            "location": "Bengaluru",
            "bank_name": "N/A",
            "bank_account_masked": "N/A",
            "pan": "N/A",
            "uan": "N/A",
        },
        "period": {
            "label": period,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "paid_days": (end - start).days + 1,
            "lop_days": 0,
            "payment_date": end.isoformat(),
        },
        "earnings_rows": rows(earnings),
        "deductions_rows": rows(deductions),
        "employer_contributions_rows": rows([("PF (Employer)", PF_EMPLOYER)]),
        "totals": {
            "gross_formatted": money(gross),
            "deductions_formatted": money(total_deductions),
            "net_formatted": money(net),
            "net_in_words": f"{money(net)} only",
        },
        "meta": {"generated_at": f"{end.isoformat()} 12:00:00 UTC"},
    }
    return context, {"gross": gross, "deductions": total_deductions, "net": net}


# --------------------------------------------------------------------------- Drive


def drive_client():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    from services.payroll.storage.config import drive_credentials_path

    credentials = service_account.Credentials.from_service_account_file(
        drive_credentials_path(), scopes=[WRITE_SCOPE]
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def find_child(drive, parent_id: str, name: str, mime: str | None = None) -> list[dict]:
    query = f"'{parent_id}' in parents and name = '{_escape(name)}' and trashed = false"
    if mime:
        query += f" and mimeType = '{mime}'"
    return drive.files().list(
        q=query,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
        fields="files(id,name,mimeType,size,parents,createdTime)",
    ).execute().get("files", [])


def ensure_folder(drive, parent_id: str, name: str) -> str:
    found = find_child(drive, parent_id, name, FOLDER_MIME)
    if len(found) > 1:
        raise RuntimeError(f"more than one folder named {name!r} under {parent_id}")
    if found:
        return found[0]["id"]
    created = drive.files().create(
        body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]},
        supportsAllDrives=True,
        fields="id",
    ).execute()
    return created["id"]


def upload_pdf(drive, parent_id: str, name: str, path: Path) -> dict:
    from googleapiclient.http import MediaFileUpload

    media = MediaFileUpload(str(path), mimetype=PDF, resumable=False)
    return drive.files().create(
        body={"name": name, "mimeType": PDF, "parents": [parent_id]},
        media_body=media,
        supportsAllDrives=True,
        fields="id,name,mimeType,size,parents,createdTime",
    ).execute()


# --------------------------------------------------------------------------- rendering


def render(jobs: list[dict]) -> None:
    if not jobs:
        return
    python = Path(os.environ.get("DEMO_PAYSLIP_RENDER_PYTHON") or DEFAULT_RENDER_PYTHON)
    if not python.is_file():
        raise SystemExit(
            f"No renderer Python at {python}. Set DEMO_PAYSLIP_RENDER_PYTHON to a Python with jinja2 and playwright."
        )
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as spec:
        json.dump(jobs, spec, ensure_ascii=False)
    try:
        subprocess.run([str(python), "-I", str(RENDERER), spec.name], check=True)
    finally:
        os.unlink(spec.name)
    for job in jobs:
        if not Path(job["output"]).read_bytes().startswith(b"%PDF-"):
            raise RuntimeError(f"renderer did not produce a PDF: {job['output']}")


# --------------------------------------------------------------------------- main flow


def load_people(db) -> tuple[list[dict], list[str]]:
    people, missing = [], []
    for pay in DEMO_PAY:
        login = db.scalars(
            select(nc_user).where(func.lower(nc_user.emailID) == pay.email, nc_user.deleted.is_(False))
        ).one_or_none()
        employee = (
            db.scalars(
                select(nc_EmployeeDetails).where(
                    nc_EmployeeDetails.user_id == login.user_id, nc_EmployeeDetails.deleted.is_(False)
                )
            ).one_or_none()
            if login
            else None
        )
        if login is None or employee is None or employee.employee_code is None:
            missing.append(pay.email)
            continue
        designation = db.scalars(
            select(nc_job_role.job_role).where(nc_job_role.job_code == employee.job_code, nc_job_role.status == 1)
        ).first() or "N/A"
        people.append({"pay": pay, "login": login, "employee": employee, "designation": designation})
    return people, missing


def latest_rows(db, user_id, period: str) -> list[nc_payslip]:
    return list(
        db.scalars(
            select(nc_payslip)
            .where(nc_payslip.job_code == user_id, nc_payslip.pay_period == period)
            .order_by(nc_payslip.version.desc())
        ).all()
    )


def run(*, replace: bool) -> dict:
    from services.payroll.storage.config import drive_folder_id

    summary = {"rendered": [], "uploaded": [], "reused_files": [], "registered": [], "unchanged": [],
               "conflicts": [], "missing_employees": []}
    drive = drive_client()
    root = drive_folder_id()
    demo_root = ensure_folder(drive, root, DEMO_FOLDER)

    with SessionLocal() as db:
        people, summary["missing_employees"] = load_people(db)
        publisher = db.scalars(
            select(nc_user).where(func.lower(nc_user.emailID) == PUBLISHER_EMAIL, nc_user.deleted.is_(False))
        ).one()

        # Decide what each employee/period needs.
        plan = []
        for person in people:
            code = person["employee"].employee_code
            folder = ensure_folder(drive, demo_root, str(code))
            for period in PERIODS:
                rows = latest_rows(db, person["login"].user_id, period)
                current = rows[0] if rows else None
                version = 1 if current is None else current.version
                name = filename(code, period, version)
                if current is not None and not current.payslip_drive_file_id:
                    summary["conflicts"].append(
                        f"{name}: database row {current.payslip_code} has no Drive file; not changed"
                    )
                    continue
                if current is not None:
                    in_folder = {f["id"] for f in find_child(drive, folder, name, PDF)}
                    if current.payslip_drive_file_id in in_folder:
                        summary["unchanged"].append(name)
                        continue
                    if not replace:
                        summary["conflicts"].append(
                            f"{name}: database row {current.payslip_code} points to "
                            f"{current.payslip_drive_file_id}, which is not that file in Drive (use --replace)"
                        )
                        continue
                    version = current.version + 1
                    name = filename(code, period, version)
                plan.append({"person": person, "period": period, "folder": folder, "name": name,
                             "version": version, "supersedes": current if replace and current else None})

        # Reuse files already in Drive; render and upload only what is missing.
        jobs = []
        workdir = Path(tempfile.mkdtemp(prefix="nucleus-demo-payslips-"))
        for item in plan:
            existing = find_child(drive, item["folder"], item["name"], PDF)
            if len(existing) > 1:
                raise RuntimeError(f"duplicate Drive files named {item['name']}; resolve before re-running")
            if existing:
                item["file"] = existing[0]
                summary["reused_files"].append(item["name"])
                continue
            context, totals = payslip_context(
                item["person"]["pay"], item["person"]["employee"], item["person"]["designation"], item["period"]
            )
            item["local"] = workdir / item["name"]
            item["totals"] = totals
            jobs.append({"output": str(item["local"]), "context": context})
        render(jobs)
        summary["rendered"] = [Path(job["output"]).name for job in jobs]

        for item in plan:
            if "file" not in item:
                item["file"] = upload_pdf(drive, item["folder"], item["name"], item["local"])
                summary["uploaded"].append(f"{item['name']} -> {item['file']['id']}")
                item["local"].unlink(missing_ok=True)

        # Register every planned row in one transaction.
        try:
            now = datetime.now(timezone.utc)
            for item in plan:
                db.add(nc_payslip(
                    job_code=item["person"]["login"].user_id,
                    payslip_name=item["name"],
                    payslip_storage_provider="google_drive",
                    payslip_drive_file_id=item["file"]["id"],
                    pay_period=item["period"],
                    lifecycle_status="published",
                    version=item["version"],
                    supersedes_payslip_code=item["supersedes"].payslip_code if item["supersedes"] else None,
                    created_by=publisher.user_id,
                    published_by=publisher.user_id,
                    published_at=now,
                ))
            db.commit()
        except BaseException:
            db.rollback()
            print("Database registration failed and was rolled back. Uploaded files kept for reconciliation:")
            for item in plan:
                print(f"  {item['name']}: Drive file {item['file']['id']}")
            raise
        summary["registered"] = [f"{item['name']} -> {item['file']['id']}" for item in plan]
        try:
            workdir.rmdir()
        except OSError:
            pass
    return summary


def check() -> list[dict]:
    """Read-only: every demo payslip row with its Drive file metadata."""
    from services.payroll.storage.config import drive_folder_id

    drive = drive_client()
    root = drive_folder_id()
    demo = find_child(drive, root, DEMO_FOLDER, FOLDER_MIME)
    report = []
    with SessionLocal() as db:
        people, missing = load_people(db)
        for person in people:
            code = person["employee"].employee_code
            folders = find_child(drive, demo[0]["id"], str(code), FOLDER_MIME) if demo else []
            for period in PERIODS:
                rows = latest_rows(db, person["login"].user_id, period)
                row = rows[0] if rows else None
                meta = None
                if row and row.payslip_drive_file_id:
                    meta = drive.files().get(
                        fileId=row.payslip_drive_file_id, supportsAllDrives=True,
                        fields="id,name,mimeType,size,parents,trashed",
                    ).execute()
                report.append({
                    "employee_code": code,
                    "user_id": str(person["login"].user_id),
                    "name": person["employee"].full_name,
                    "period": period,
                    "payslip_code": str(row.payslip_code) if row else None,
                    "status": row.lifecycle_status if row else None,
                    "version": row.version if row else None,
                    "payslip_name": row.payslip_name if row else None,
                    "drive_file_id": row.payslip_drive_file_id if row else None,
                    "created_at": row.created_at.isoformat() if row and row.created_at else None,
                    "drive_name": meta.get("name") if meta else None,
                    "drive_mime": meta.get("mimeType") if meta else None,
                    "drive_size": meta.get("size") if meta else None,
                    "drive_trashed": meta.get("trashed") if meta else None,
                    "in_employee_folder": bool(meta and folders and folders[0]["id"] in meta.get("parents", [])),
                })
        for email in missing:
            report.append({"missing_employee_record": email})
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="read-only consistency report")
    parser.add_argument("--replace", action="store_true",
                        help="supersede rows whose Drive file differs with a new version")
    args = parser.parse_args(argv)
    print("Database:", check_target())
    if not args.check:
        for key, values in run(replace=args.replace).items():
            print(f"{key}: {len(values)}")
            for value in values:
                print(f"  {value}")
    for row in check():
        print(row)
    return 0


if __name__ == "__main__":
    sys.exit(main())
