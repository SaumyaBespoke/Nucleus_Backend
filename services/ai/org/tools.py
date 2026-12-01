"""Read-only organisation tools available to every signed-in user.

* ``read_holiday_calendar``: company holidays (not sensitive; shown on the
  Calendar page to everyone).
* ``read_org_directory``: the same whole-organisation data as the Org Chart
  page, which every role sees: name, role, work email, manager, team size
  and whether someone is on approved leave today. No salary, contact or
  identity details.
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

import security
from models.leave_policy import nc_company_holiday
from services.ai.errors import tool_result
from services.org_chart import org_chart

ORG_UNAVAILABLE = "Organisation information is unavailable right now."


class HolidayArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: Optional[int] = Field(default=None, ge=2000, le=2100)
    upcoming_only: bool = Field(default=False, description="Only holidays from today onwards.")


class EmptyArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _flatten(nodes, manager=None):
    for node in nodes:
        yield node, manager
        yield from _flatten(node["reports"], node)


def org_tools(current_user: dict, db) -> list:
    @tool("read_holiday_calendar", args_schema=HolidayArguments)
    def read_holiday_calendar(year: Optional[int] = None, upcoming_only: bool = False) -> str:
        """Read company holidays for a year (default: this year). Use upcoming_only for 'holidays left'."""

        def _read():
            today = date.today()
            selected = year or today.year
            start = today if upcoming_only and selected == today.year else date(selected, 1, 1)
            rows = (
                db.query(nc_company_holiday)
                .filter(
                    nc_company_holiday.is_current.is_(True),
                    nc_company_holiday.holiday_date >= start,
                    nc_company_holiday.holiday_date <= date(selected, 12, 31),
                )
                .order_by(nc_company_holiday.holiday_date)
                .all()
            )
            return {
                "year": selected,
                "from": start.isoformat(),
                "holidays": [
                    {"date": h.holiday_date.isoformat(), "weekday": f"{h.holiday_date:%A}", "name": h.holiday_name}
                    for h in rows
                ],
            }

        return tool_result(db, _read, ORG_UNAVAILABLE)

    @tool("read_org_directory", args_schema=EmptyArguments)
    def read_org_directory() -> str:
        """Read the organisation: headcount, each person's role, manager and team size, and the
        signed-in user's own manager and direct reports. Use it for 'who is my manager',
        'who reports to X', 'how many employees' and similar questions."""

        def _read():
            viewer = security.get_request_user(current_user, db)
            chart = org_chart(db, viewer)
            people = []
            me = None
            for node, manager in _flatten(chart["roots"]):
                row = {
                    "name": node["name"],
                    "role": node["role"],
                    "manages_people": node["is_manager"],
                    "work_email": node["email"],
                    "manager": manager["name"] if manager else None,
                    "direct_reports": [r["name"] for r in node["reports"]],
                    "on_leave_today": node["on_leave_today"],
                }
                people.append(row)
                if node["is_viewer"]:
                    me = row
            counts: dict = {}
            for row in people:
                counts[row["role"]] = counts.get(row["role"], 0) + 1
            return {
                "headcount": chart["people_count"],
                "by_role": counts,
                "me": me,
                "people": people,
            }

        return tool_result(db, _read, ORG_UNAVAILABLE)

    return [read_holiday_calendar, read_org_directory]
