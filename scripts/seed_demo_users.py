"""Create or refresh five demo logins for local testing. Development only.

Usage (from the repository root)::

    NUCLEUS_DEMO_PASSWORD=<password> python -m scripts.seed_demo_users          # create / refresh
    python -m scripts.seed_demo_users --check                                   # read-only report

The password is read from ``NUCLEUS_DEMO_PASSWORD`` and is never stored in
this file or printed. It is hashed with ``security.hash_password``.

What it does, in one transaction (any failure rolls everything back):

* Bootstraps the demo Super Admin with ``people_admin._new_login``. An empty
  database has no Super Admin to act as the creator, which every application
  path requires, so this is the only account created without an actor.
* Creates the other four with ``people_admin.create_employee_profile`` acting
  as the demo Super Admin, the same service behind ``POST /hr/employees``.
* Raises the HR Admin with ``security.assign_access_level`` (Super Admin only),
  the same function behind ``PUT /admin/users/{id}/role``.
* Makes the Manager a manager the way the application does: both employees'
  ``nc_employee_details.reporting_manager_user_id`` point to the Manager's login.
  "Manager" is not an access level.
* Gives every demo profile an active job role (designation) in ``nc_job_role``.

Only rows belonging to the five demo emails are read for update or changed.
Running it again creates nothing new; it resets drifted demo fields
(names, joining date, role, reporting manager, designation, password) to the
values below.

Then a second stage (skipped with ``--accounts-only``) fills demo details
through the application's own REST routes, signed in as each demo user, so
every request schema, validator and permission check applies:

* Profile details, each person acting on their own record: contact
  (``POST /addcontactInfo``), demographics (``PUT /me/demographics``), one
  emergency contact, one education entry, one previous employment, and online
  presence. No bank, identification, family or nominee data is added. Date of
  birth and nationality stay empty because the application blocks them on
  every update path.
* 20 days of Earned Leave for leave year 2026 for the HR Admin, the Manager and
  both employees, posted by the demo HR Admin through
  ``POST /leaves/adjustments`` (an ``hr_adjustment`` credit). A fixed token per
  person makes the credit idempotent: re-running never adds a second 20 days.

Each REST call commits on its own, so this stage is idempotent per step rather
than one transaction: existing sections are left as they are.

Safety: it refuses to run unless ``DATABASE_URL`` targets the
``nucleus_upt_be`` development database (``localhost:5434/nucleus``).
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from dataclasses import dataclass
from datetime import date
from types import SimpleNamespace
from urllib.parse import urlsplit

from sqlalchemy import func, select, text

import models.client  # noqa: F401  (nc_job_role foreign-key target)
import models.project  # noqa: F401  (nc_job_role foreign-key target)
import security
from database import DATABASE_URL, SessionLocal
from models.employeeDetails import nc_EmployeeDetails
from models.jobDetails import nc_job_role
from models.user import nc_user
from services import people_admin

PASSWORD_ENV = "NUCLEUS_DEMO_PASSWORD"
EXPECTED_TARGET = {"host": {"localhost", "127.0.0.1"}, "port": 5434, "database": "nucleus"}


@dataclass(frozen=True)
class DemoAccount:
    key: str
    email: str
    first_name: str
    last_name: str
    access_level: int
    designation: str
    responsibilities: str
    date_of_joining: date
    reports_to: str | None = None


SUPER_ADMIN = DemoAccount(
    "super_admin", "superadmin@nucleus-demo.example.com", "Arjun", "Mehta",
    security.ORGANIZATION_ADMIN, "Director of Operations",
    "Owns platform administration: roles, Super Admins and removal approvals.",
    date(2024, 1, 8),
)
HR_ADMIN = DemoAccount(
    "hr_admin", "hr.admin@nucleus-demo.example.com", "Kavya", "Iyer",
    security.HR_ADMIN, "HR Manager",
    "Runs HR operations: leave administration, holidays, employee records and policies.",
    date(2024, 3, 4),
)
MANAGER = DemoAccount(
    "manager", "manager@nucleus-demo.example.com", "Rohan", "Verma",
    security.EMPLOYEE, "Engineering Manager",
    "Leads the product engineering team and approves the team's leave.",
    date(2024, 6, 3),
)
EMPLOYEE_1 = DemoAccount(
    "employee_1", "ananya.rao@nucleus-demo.example.com", "Ananya", "Rao",
    security.EMPLOYEE, "Software Engineer",
    "Builds and maintains product features.",
    date(2025, 2, 10), reports_to="manager",
)
EMPLOYEE_2 = DemoAccount(
    "employee_2", "vikram.nair@nucleus-demo.example.com", "Vikram", "Nair",
    security.EMPLOYEE, "QA Engineer",
    "Tests releases and maintains automated test suites.",
    date(2025, 7, 14), reports_to="manager",
)
# Creation order matters: the Super Admin acts for the rest; the Manager
# must exist before the employees who report to them.
ACCOUNTS = (SUPER_ADMIN, HR_ADMIN, MANAGER, EMPLOYEE_1, EMPLOYEE_2)
DEMO_EMAILS = tuple(account.email for account in ACCOUNTS)


def check_target() -> str:
    """Refuse any database other than the nucleus_upt_be development one."""
    url = urlsplit(DATABASE_URL)
    database = url.path.lstrip("/")
    if (
        url.hostname not in EXPECTED_TARGET["host"]
        or url.port != EXPECTED_TARGET["port"]
        or database != EXPECTED_TARGET["database"]
    ):
        raise SystemExit(
            f"Refusing to run: DATABASE_URL targets {url.hostname}:{url.port}/{database}, "
            "not the nucleus_upt_be development database localhost:5434/nucleus."
        )
    return f"{url.hostname}:{url.port}/{database}"


def _login(db, email: str):
    return db.scalars(
        select(nc_user).where(func.lower(nc_user.emailID) == email, nc_user.deleted.is_(False))
    ).one_or_none()


def _profile(db, user_id):
    return db.scalars(
        select(nc_EmployeeDetails).where(
            nc_EmployeeDetails.user_id == user_id, nc_EmployeeDetails.deleted.is_(False)
        )
    ).one_or_none()


def _full_name(account: DemoAccount) -> str:
    return f"{account.first_name} {account.last_name}"


def _ensure_profile(db, *, actor_id, login, account: DemoAccount, manager_id):
    """Create the profile like create_employee_profile does, or reset drifted fields."""
    profile = _profile(db, login.user_id)
    if profile is None:
        profile = nc_EmployeeDetails(
            user_id=login.user_id,
            is_disabled=False,
            consent_given=False,
            deleted=False,
            created_by=actor_id,
        )
        db.add(profile)
    profile.first_name = account.first_name
    profile.middle_name = None
    profile.last_name = account.last_name
    profile.full_name = _full_name(account)
    profile.date_of_joining = account.date_of_joining
    profile.last_working_date = None
    profile.reporting_manager_user_id = manager_id
    db.flush()
    return profile


def _ensure_job_role(db, *, actor_id, profile, account: DemoAccount) -> None:
    roles = db.scalars(
        select(nc_job_role).where(nc_job_role.job_code == profile.job_code, nc_job_role.status == 1)
    ).all()
    if len(roles) > 1:
        raise RuntimeError(f"{account.email} has more than one active job role; not changing it")
    if roles:
        role = roles[0]
    else:
        role = nc_job_role(job_code=profile.job_code, status=1, created_by=actor_id)
        db.add(role)
    role.job_role = account.designation
    role.job_responsiblities = account.responsibilities
    db.flush()


def _ensure_login_fields(login, account: DemoAccount, password: str) -> None:
    login.firstName = account.first_name
    login.lastName = account.last_name
    login.status = 1
    if not login.password or not security.verify_password(password, login.password):
        login.password = security.hash_password(password)


def seed(password: str) -> dict:
    created, updated = [], []
    with SessionLocal() as db:
        try:
            # 1. Super Admin: bootstrap through the application's own login factory.
            super_admin = _login(db, SUPER_ADMIN.email)
            if super_admin is None:
                super_admin = people_admin._new_login(
                    db,
                    actor=SimpleNamespace(user_id=None),
                    email=SUPER_ADMIN.email,
                    password=password,
                    first_name=SUPER_ADMIN.first_name,
                    last_name=SUPER_ADMIN.last_name,
                    access_level=security.ORGANIZATION_ADMIN,
                )
                created.append(SUPER_ADMIN.email)
            elif super_admin.accessLevel != security.ORGANIZATION_ADMIN:
                # A Super Admin cannot change their own role, so reset the demo row directly.
                super_admin.accessLevel = security.ORGANIZATION_ADMIN
                updated.append(f"{SUPER_ADMIN.email}: access level")
            _ensure_login_fields(super_admin, SUPER_ADMIN, password)
            actor = super_admin
            logins = {SUPER_ADMIN.key: super_admin}

            # 2. Everyone else through create_employee_profile, acting as the Super Admin.
            for account in ACCOUNTS[1:]:
                login = _login(db, account.email)
                manager_id = logins[account.reports_to].user_id if account.reports_to else None
                if login is None:
                    result = people_admin.create_employee_profile(
                        db,
                        actor=actor,
                        email=account.email,
                        password=password,
                        first_name=account.first_name,
                        middle_name=None,
                        last_name=account.last_name,
                        date_of_joining=account.date_of_joining,
                        reporting_manager_user_id=manager_id,
                    )
                    login = db.get(nc_user, uuid.UUID(result["member_id"]))
                    created.append(account.email)
                _ensure_login_fields(login, account, password)
                if login.accessLevel != account.access_level:
                    security.assign_access_level(
                        db,
                        actor_user_id=actor.user_id,
                        target_user_id=login.user_id,
                        access_level=account.access_level,
                    )
                    updated.append(f"{account.email}: access level {account.access_level}")
                logins[account.key] = login

            # 3. Profiles (the Super Admin's included) and designations.
            for account in ACCOUNTS:
                login = logins[account.key]
                manager_id = logins[account.reports_to].user_id if account.reports_to else None
                profile = _ensure_profile(
                    db, actor_id=actor.user_id, login=login, account=account, manager_id=manager_id
                )
                _ensure_job_role(db, actor_id=actor.user_id, profile=profile, account=account)

            db.commit()
        except BaseException:
            db.rollback()
            raise
    return {"created": created, "updated": updated}


LEAVE_YEAR = 2026
LEAVE_DAYS = 20
LEAVE_CREDIT_DATE = date(2026, 12, 8)
LEAVE_ACCOUNTS = ("hr_admin", "manager", "employee_1", "employee_2")

# Dummy, non-sensitive profile details. Phone numbers use the 98450 000xx
# range and personal emails use the reserved example.com domain.
PROFILE_DETAILS = {
    "super_admin": {
        "contact": {"personal_email": "arjun.mehta.home@example.com", "mobile_number": "+919845000011",
                    "current_address_line1": "12, 4th Cross, Indiranagar", "current_city": "Bengaluru",
                    "current_state": "Karnataka", "current_country": "India", "current_postal_code": "560038"},
        "demographics": {"gender": "Male", "bloodGroup": "B+", "maritalStatus": "Married",
                         "spouseName": "Meera Mehta", "marriageDate": "2012-11-25"},
        "emergency": {"contact_name": "Meera Mehta", "relationship": "Spouse", "phone": "+919845000012"},
        "education": {"institution": "Indian Institute of Management Bangalore", "degree": "MBA",
                      "specialization": "Operations", "start_year": 2008, "end_year": 2010,
                      "score": "3.6", "score_type": "cgpa"},
        "experience": {"employer": "Northwind Systems", "designation": "Operations Manager",
                       "start_date": "2012-04-02", "end_date": "2023-12-29", "location": "Bengaluru"},
        "online": {"linkedin_url": "https://www.linkedin.com/in/arjun-mehta-demo"},
    },
    "hr_admin": {
        "contact": {"personal_email": "kavya.iyer.home@example.com", "mobile_number": "+919845000021",
                    "current_address_line1": "8, Jayanagar 4th Block", "current_city": "Bengaluru",
                    "current_state": "Karnataka", "current_country": "India", "current_postal_code": "560011"},
        "demographics": {"gender": "Female", "bloodGroup": "O+", "maritalStatus": "Single"},
        "emergency": {"contact_name": "Lakshmi Iyer", "relationship": "Mother", "phone": "+919845000022"},
        "education": {"institution": "Christ University", "degree": "MBA",
                      "specialization": "Human Resources", "start_year": 2014, "end_year": 2016,
                      "score": "78", "score_type": "percentage"},
        "experience": {"employer": "Contoso Services", "designation": "HR Business Partner",
                       "start_date": "2016-07-01", "end_date": "2024-02-23", "location": "Bengaluru"},
        "online": {"linkedin_url": "https://www.linkedin.com/in/kavya-iyer-demo"},
    },
    "manager": {
        "contact": {"personal_email": "rohan.verma.home@example.com", "mobile_number": "+919845000031",
                    "current_address_line1": "221, HSR Layout Sector 2", "current_city": "Bengaluru",
                    "current_state": "Karnataka", "current_country": "India", "current_postal_code": "560102"},
        "demographics": {"gender": "Male", "bloodGroup": "A+", "maritalStatus": "Married",
                         "spouseName": "Priya Verma", "marriageDate": "2019-02-14"},
        "emergency": {"contact_name": "Priya Verma", "relationship": "Spouse", "phone": "+919845000032"},
        "education": {"institution": "National Institute of Technology Karnataka", "degree": "B.Tech",
                      "specialization": "Computer Science", "start_year": 2009, "end_year": 2013,
                      "score": "8.4", "score_type": "cgpa"},
        "experience": {"employer": "Fabrikam Software", "designation": "Senior Software Engineer",
                       "start_date": "2013-07-15", "end_date": "2024-05-24", "location": "Pune"},
        "online": {"linkedin_url": "https://www.linkedin.com/in/rohan-verma-demo",
                   "github_url": "https://github.com/rohan-verma-demo"},
    },
    "employee_1": {
        "contact": {"personal_email": "ananya.rao.home@example.com", "mobile_number": "+919845000041",
                    "current_address_line1": "45, Koramangala 5th Block", "current_city": "Bengaluru",
                    "current_state": "Karnataka", "current_country": "India", "current_postal_code": "560095"},
        "demographics": {"gender": "Female", "bloodGroup": "AB+", "maritalStatus": "Single"},
        "emergency": {"contact_name": "Suresh Rao", "relationship": "Father", "phone": "+919845000042"},
        "education": {"institution": "RV College of Engineering", "degree": "B.E.",
                      "specialization": "Information Science", "start_year": 2018, "end_year": 2022,
                      "score": "8.9", "score_type": "cgpa"},
        "experience": {"employer": "Tailspin Labs", "designation": "Associate Software Engineer",
                       "start_date": "2022-07-11", "end_date": "2025-01-31", "location": "Bengaluru"},
        "online": {"linkedin_url": "https://www.linkedin.com/in/ananya-rao-demo",
                   "github_url": "https://github.com/ananya-rao-demo"},
    },
    "employee_2": {
        "contact": {"personal_email": "vikram.nair.home@example.com", "mobile_number": "+919845000051",
                    "current_address_line1": "17, Whitefield Main Road", "current_city": "Bengaluru",
                    "current_state": "Karnataka", "current_country": "India", "current_postal_code": "560066"},
        "demographics": {"gender": "Male", "bloodGroup": "O-", "maritalStatus": "Single"},
        "emergency": {"contact_name": "Anil Nair", "relationship": "Brother", "phone": "+919845000052"},
        "education": {"institution": "Cochin University of Science and Technology", "degree": "B.Tech",
                      "specialization": "Electronics", "start_year": 2017, "end_year": 2021,
                      "score": "74", "score_type": "percentage"},
        "experience": {"employer": "Litware Testing", "designation": "QA Analyst",
                       "start_date": "2021-08-02", "end_date": "2025-06-27", "location": "Kochi"},
        "online": {"linkedin_url": "https://www.linkedin.com/in/vikram-nair-demo"},
    },
}


def _api(client, method: str, path: str, token: str, *, json=None, ok=(200,)):
    response = client.request(method, f"/api/1.0{path}", json=json,
                              headers={"Authorization": f"Bearer {token}"})
    if response.status_code not in ok:
        raise RuntimeError(f"{method} {path} -> {response.status_code}: {response.text[:300]}")
    return response


def seed_details(password: str) -> list[str]:
    """Fill demo profile details and leave credits through the REST API."""
    from fastapi.testclient import TestClient

    from main import app

    done: list[str] = []
    with SessionLocal() as db:
        job_codes = {}
        for account in ACCOUNTS:
            login = _login(db, account.email)
            job_codes[account.key] = str(_profile(db, login.user_id).job_code)

    with TestClient(app) as client:
        tokens = {}
        for account in ACCOUNTS:
            response = client.post("/api/1.0/userlogin",
                                   json={"member_email": account.email, "member_password": password})
            if response.status_code != 200:
                raise RuntimeError(f"login failed for {account.email}: {response.status_code}")
            tokens[account.key] = response.json()["access_token"]

        for account in ACCOUNTS:
            token, details = tokens[account.key], PROFILE_DETAILS[account.key]
            if _api(client, "GET", "/getcontactInfo", token, ok=(200, 404)).status_code == 404:
                _api(client, "POST", "/addcontactInfo", token,
                     json={**details["contact"], "same_as_current": True,
                           "preferred_communication_language": "English"})
                done.append(f"{account.email}: contact")
            _api(client, "PUT", "/me/demographics", token, json=details["demographics"])
            _api(client, "PUT", "/onlinePresence", token, json=details["online"])

            emergency = _api(client, "GET", "/getEmergencyContacts", token).json()
            if not any(row.get("contact_name") == details["emergency"]["contact_name"]
                       for row in emergency.get("data") or emergency.get("emergencyContacts") or []):
                _api(client, "POST", "/addEmergencyContact", token,
                     json={**details["emergency"], "is_primary": True})
                done.append(f"{account.email}: emergency contact")

            education = _api(client, "GET", "/getEducation", token).json()
            if not any(row.get("institution") == details["education"]["institution"]
                       for row in education.get("data") or education.get("education") or []):
                _api(client, "POST", "/addEducation", token, json=details["education"])
                done.append(f"{account.email}: education")

            experience = _api(client, "GET", "/getPreviousEmployment", token).json()
            if not any(row.get("employer") == details["experience"]["employer"]
                       for row in experience.get("data") or experience.get("previousEmployment") or []):
                _api(client, "POST", "/addPreviousEmployment", token, json=details["experience"])
                done.append(f"{account.email}: previous employment")

        for key in LEAVE_ACCOUNTS:
            _api(client, "POST", "/leaves/adjustments", tokens["hr_admin"], json={
                "job_code": job_codes[key],
                "type_code": "EL",
                "leave_year": LEAVE_YEAR,
                "quantity": str(LEAVE_DAYS),
                "reason": "Demo setup: opening Earned Leave credit for testing",
                "token": f"demo-seed-el-{LEAVE_YEAR}-{key}",
                "credit_date": LEAVE_CREDIT_DATE.isoformat(),
            })
        done.append(f"leave credits ensured for {', '.join(LEAVE_ACCOUNTS)}")
    return done


def report() -> list[dict]:
    """Read-only view of the five demo accounts."""
    rows = []
    with SessionLocal() as db:
        logins = {}
        for account in ACCOUNTS:
            login = _login(db, account.email)
            logins[account.key] = login
            profile = _profile(db, login.user_id) if login else None
            role = (
                db.scalars(
                    select(nc_job_role.job_role).where(
                        nc_job_role.job_code == profile.job_code, nc_job_role.status == 1
                    )
                ).first()
                if profile
                else None
            )
            manager = (
                db.get(nc_user, profile.reporting_manager_user_id)
                if profile and profile.reporting_manager_user_id
                else None
            )
            rows.append(
                {
                    "email": account.email,
                    "exists": login is not None,
                    "active": security.account_is_active(login) if login else False,
                    "access_level": login.accessLevel if login else None,
                    "access": security.access_name(login.accessLevel) if login else None,
                    "role": people_admin.role_label(login.accessLevel) if login else None,
                    "employee_code": profile.employee_code if profile else None,
                    "name": profile.full_name if profile else None,
                    "designation": role,
                    "date_of_joining": profile.date_of_joining.isoformat() if profile and profile.date_of_joining else None,
                    "reports_to": manager.emailID if manager else None,
                }
            )
        duplicates = db.execute(
            text(
                'select lower("emailID"), count(*) from nc_user where lower("emailID") = any(:emails) '
                "and deleted is false group by 1 having count(*) > 1"
            ),
            {"emails": list(DEMO_EMAILS)},
        ).all()
        if duplicates:
            raise SystemExit(f"Duplicate demo logins found: {duplicates}")
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only report the demo accounts")
    parser.add_argument("--accounts-only", action="store_true",
                        help="skip profile details and leave credits")
    args = parser.parse_args(argv)
    target = check_target()
    print(f"Database: {target}")
    if not args.check:
        password = os.environ.get(PASSWORD_ENV, "")
        if len(password) < people_admin.MIN_PASSWORD_LENGTH:
            raise SystemExit(
                f"Set {PASSWORD_ENV} to the demo password "
                f"(at least {people_admin.MIN_PASSWORD_LENGTH} characters)."
            )
        result = seed(password)
        print("Created:", ", ".join(result["created"]) or "none")
        print("Updated:", ", ".join(result["updated"]) or "none")
        if not args.accounts_only:
            for line in seed_details(password):
                print("Details:", line)
    for row in report():
        print(row)
    return 0


if __name__ == "__main__":
    sys.exit(main())
