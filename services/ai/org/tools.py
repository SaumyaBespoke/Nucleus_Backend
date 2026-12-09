"""Read-only organisation tools available to every signed-in user.

* ``read_holiday_calendar``: company holidays (not sensitive; shown on the
  Calendar page to everyone).
* ``read_org_directory``: the same whole-organisation data as the Org Chart
  page, which every role sees: name, role, work email, manager, team size
  and whether someone is on approved leave today. No salary, contact or
  identity details.
* ``read_colleague_details``: for any colleague, exactly the five read-only
  details everyone may see (QA #9): name, work email, phone, blood group and
  emergency contact number. Nothing else (no address, birth date, family,
  salary, leave, bank or ID data).
"""

from __future__ import annotations

import calendar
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
    month: Optional[int] = Field(
        default=None, ge=1, le=12, description="Only this month of the year (1-12), e.g. for 'next month'."
    )


class EmptyArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ColleagueArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=100, description="The colleague's name as the user said it (first, last or full name).")


COLLEAGUE_FIELDS = ("name", "email", "phone", "blood_group", "emergency_contact_number")


def match_colleagues(people: list[dict], spoken: str, limit: int = 5) -> list[dict]:
    """People whose name matches what the user said (full name, or every word of it), best first."""
    words = [w for w in " ".join(str(spoken or "").lower().replace("'s", " ").split()).split() if len(w) > 1]
    if not words:
        return []
    exact, partial = [], []
    for person in people:
        name = " ".join(str(person.get("name") or "").lower().split())
        parts = set(name.split())
        if name == " ".join(words):
            exact.append(person)
        elif all(w in parts or any(p.startswith(w) for p in parts) for w in words):
            partial.append(person)
    return (exact + partial)[:limit]


def _flatten(nodes, manager=None):
    for node in nodes:
        yield node, manager
        yield from _flatten(node["reports"], node)


def org_tools(current_user: dict, db) -> list:
    @tool("read_holiday_calendar", args_schema=HolidayArguments)
    def read_holiday_calendar(
        year: Optional[int] = None, upcoming_only: bool = False, month: Optional[int] = None
    ) -> str:
        """Read company holidays for a year (default: this year), optionally one month of it.

        Use upcoming_only for 'holidays left'. ``next_holiday`` is always the first company holiday
        from today onwards in any year (for 'when is the next holiday'). Only HR Admin enters holidays;
        an empty list means none are configured, never that the model should guess.
        """

        def _read():
            today = date.today()
            selected = year or today.year
            start = date(selected, month or 1, 1)
            end = date(selected, month or 12, calendar.monthrange(selected, month or 12)[1])
            if upcoming_only and start < today:
                start = today
            current = nc_company_holiday.is_current.is_(True)
            rows = (
                db.query(nc_company_holiday)
                .filter(current, nc_company_holiday.holiday_date >= start, nc_company_holiday.holiday_date <= end)
                .order_by(nc_company_holiday.holiday_date)
                .all()
                if start <= end
                else []
            )
            upcoming = (
                db.query(nc_company_holiday)
                .filter(current, nc_company_holiday.holiday_date >= today)
                .order_by(nc_company_holiday.holiday_date)
                .first()
            )
            period = f"{calendar.month_name[month]} {selected}" if month else str(selected)
            result = {
                "year": selected,
                "month": month,
                "today": today.isoformat(),
                "from": start.isoformat(),
                "to": end.isoformat(),
                "next_holiday": (
                    {"date": upcoming.holiday_date.isoformat(), "weekday": f"{upcoming.holiday_date:%A}",
                     "name": upcoming.holiday_name}
                    if upcoming else None
                ),
                # Status is worked out here, not by the model (it marked past holidays as upcoming).
                "holidays": [
                    {
                        "date": h.holiday_date.isoformat(),
                        "weekday": f"{h.holiday_date:%A}",
                        "name": h.holiday_name,
                        "status": "Past" if h.holiday_date < today else ("Today" if h.holiday_date == today else "Upcoming"),
                    }
                    for h in rows
                ],
            }
            if not rows:
                result["message"] = (
                    f"No {'upcoming ' if upcoming_only else ''}company holidays are currently configured "
                    f"for {period}. Say exactly that; do not suggest or invent any holiday."
                )
            return result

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

    @tool("read_colleague_details", args_schema=ColleagueArguments)
    def read_colleague_details(name: str) -> str:
        """Look up a colleague's basic details: name, work email, phone, blood group and emergency
        contact number. Read-only, available to every employee for any colleague. Use it for
        questions like 'what is Diya's phone number', 'Rohan's blood group', 'contact details of X'.
        No other personal data about colleagues is available."""

        def _read():
            viewer = security.get_request_user(current_user, db)
            chart = org_chart(db, viewer)
            people = [node for node, _manager in _flatten(chart["roots"])]
            matches = match_colleagues(people, name)
            if not matches:
                return {"found": False, "searched_for": name}
            return {
                "found": True,
                "colleagues": [
                    {field: (node.get(field) or "Not added") for field in COLLEAGUE_FIELDS} for node in matches
                ],
                "note": "Only these five details are available about colleagues; they are read-only.",
            }

        return tool_result(db, _read, ORG_UNAVAILABLE)

    return [read_holiday_calendar, read_org_directory, read_colleague_details]
