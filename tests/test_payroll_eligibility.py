"""Unit tests for payroll employee eligibility."""

from unittest.mock import Mock

from sqlalchemy.dialects import postgresql

from models.employeeDetails import nc_EmployeeDetails
from models.user import nc_user
from services.payroll.calculation import eligible_payroll_employee_query


def _compiled_filters():
    db = Mock()
    query = Mock()
    db.query.return_value = query
    query.join.return_value = query
    query.filter.return_value = query

    eligible_payroll_employee_query(db)

    db.query.assert_called_once_with(nc_user, nc_EmployeeDetails)
    query.join.assert_called_once()
    join_args = query.join.call_args.args
    assert join_args[0] is nc_EmployeeDetails

    join_sql = str(
        join_args[1].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "nc_employee_details.user_id = nc_user.user_id" in join_sql

    criteria = query.filter.call_args.args
    return [
        str(
            criterion.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        for criterion in criteria
    ]


def test_employee_and_hr_admin_roles_are_payroll_eligible():
    filters = _compiled_filters()
    role_filters = [item for item in filters if "accessLevel" in item]

    assert len(role_filters) == 1
    assert "IN (1, 5)" in role_filters[0]


def test_payroll_eligibility_requires_active_account_and_profile():
    filters = _compiled_filters()

    assert any("status = 1" in item for item in filters)
    assert any("nc_user.deleted IS false" in item for item in filters)
    assert any("nc_employee_details.deleted IS false" in item for item in filters)
