"""QA #8 and #10: "show my profile" returns the full profile, with job details.

Runs on nucleus_alembic_scratch through the shared ``postgres_db`` fixture.
"""

import itertools
import json
import uuid
from datetime import date

import pytest
from sqlalchemy import text

import security
from models.emergencyContact import nc_EmergencyContact
from models.employeeDetails import nc_EmployeeDetails
from models.jobDetails import nc_job_role
from models.project import nc_project
from models.user import nc_user
from services.ai.employee.full_profile import own_full_profile
from services.ai.employee.tools import employee_tools

_CODES = itertools.count(870000)


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    from models.bankDetails import nc_BankDetails
    from models.client import nc_client
    from models.contactinfo import nc_ContactDetails
    from models.education import nc_Education
    from models.employeeDocument import nc_EmployeeDocument
    from models.familyDetails import nc_FamilyDetails
    from models.identificationDetails import nc_Identification
    from models.nominee import nc_Nominee
    from models.previousEmployment import nc_PreviousEmployment
    from models.profileChange import nc_ProfileChange

    connection = postgres_db.connection()
    # Created inside the rolled-back test transaction when the scratch schema lacks them.
    for model in (
        nc_client, nc_project, nc_job_role, nc_EmergencyContact, nc_ContactDetails, nc_Education,
        nc_PreviousEmployment, nc_FamilyDetails, nc_Nominee, nc_BankDetails, nc_EmployeeDocument,
        nc_Identification, nc_ProfileChange,
    ):
        model.__table__.create(connection, checkfirst=True)
    return postgres_db


def _user(db, first="Diya", last="Patel", access=security.EMPLOYEE) -> nc_user:
    row = nc_user(
        user_code=next(_CODES),
        firstName=first,
        lastName=last,
        emailID=f"{first.lower()}.{next(_CODES)}@example.test",
        accessLevel=access,
        status=1,
        deleted=False,
    )
    db.add(row)
    db.flush()
    return row


def _employee(db, user: nc_user, manager: nc_user) -> nc_EmployeeDetails:
    row = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Diya",
        last_name="Patel",
        full_name="Diya Patel",
        blood_group="O+",
        gender="Female",
        date_of_joining=date(2024, 6, 3),
        reporting_manager_user_id=manager.user_id,
        deleted=False,
    )
    db.add(row)
    db.flush()
    return row


def test_full_profile_has_job_details_and_sections(db):
    manager = _user(db, "Kavya", "Rao")
    member = _user(db)
    employee = _employee(db, member, manager)
    project = nc_project(project_Name="Atlas Payroll", project_status=1)
    db.add(project)
    db.flush()
    db.add(nc_job_role(
        job_code=employee.job_code,
        job_role="Software Engineer",
        job_responsiblities="Build HR services",
        project_code=project.project_code,
        status=1,
    ))
    db.add(nc_EmergencyContact(
        employee_code=employee.employee_code,
        job_code=employee.job_code,
        contact_name="Rahul Patel",
        relationship="Brother",
        phone="9876543210",
        is_primary=True,
    ))
    db.flush()

    profile = own_full_profile(db, {"member_id": str(member.user_id)})

    assert profile["found"] is True
    assert profile["personal"]["name"] == "Diya Patel"
    assert profile["personal"]["blood_group"] == "O+"
    job = profile["job"]
    assert job["job_title"] == "Software Engineer"
    assert job["responsibilities"] == "Build HR services"
    assert job["project"] == "Atlas Payroll"
    assert job["date_of_joining"] == "2024-06-03"
    assert job["reporting_manager"]["name"] == "Kavya Rao"
    assert job["employee_code"] == employee.employee_code
    assert profile["emergency_contacts"] == [
        {"contact_name": "Rahul Patel", "relationship": "Brother", "phone": "9876543210", "is_primary": True}
    ]
    assert profile["education"] == [] and profile["previous_employment"] == []
    assert profile["family_members_on_file"] == 0

    rendered = json.dumps(profile, default=str)
    # Internal ids and identity/bank data never reach the assistant.
    assert str(employee.job_code) not in rendered

    def keys(value):
        if isinstance(value, dict):
            for key, inner in value.items():
                yield key.lower()
                yield from keys(inner)
        elif isinstance(value, list):
            for inner in value:
                yield from keys(inner)

    found = set(keys(profile))
    assert not found & {"tid", "job_code", "pan", "pan_number", "aadhaar", "aadhaar_number",
                        "account_number", "ifsc", "bank_name"}


def test_full_profile_tool_is_bound_and_own_only(db):
    manager = _user(db, "Kavya", "Rao")
    member = _user(db)
    _employee(db, member, manager)
    tools = {t.name: t for t in employee_tools({"member_id": str(member.user_id)}, db)}

    assert "read_my_full_profile" in tools
    shown = json.loads(tools["read_my_full_profile"].invoke({}))
    assert shown["personal"]["name"] == "Diya Patel"
    # The tool takes no arguments, so it cannot be pointed at someone else.
    assert tools["read_my_full_profile"].args == {}


def test_full_profile_without_employee_record(db):
    member = _user(db, "No", "Record")
    assert own_full_profile(db, {"member_id": str(member.user_id)}) == {"found": False}
    assert own_full_profile(db, {"member_id": str(uuid.uuid4())}) == {"found": False}
