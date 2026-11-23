from sqlalchemy import column
from sqlalchemy.dialects import postgresql

from services.payroll.tds import tds_line_filter


def test_tds_line_filter_matches_case_insensitively():
    expression = tds_line_filter(column("line_key"))
    compiled = str(
        expression.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )

    assert compiled == "lower(line_key) = 'tds'"
