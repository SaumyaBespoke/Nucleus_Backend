"""Does a name the assistant was given refer to a given employee record?

Used to refuse a confirmation when the name the model supplied does not match the
record behind the id it supplied (H-10). Callers check authorization first and
only then compare, so a mismatch reply never reveals a record to someone who may
not see it.
"""

from __future__ import annotations


def names_match(spoken_name, employee) -> bool:
    """Whether ``spoken_name`` is this employee's full, first or last name (or part of the full name)."""
    spoken = " ".join(str(spoken_name or "").lower().split())
    if not spoken:
        return False
    full = " ".join(str(getattr(employee, "full_name", None) or "").lower().split())
    parts = {p for p in (getattr(employee, "first_name", None), getattr(employee, "last_name", None)) if p}
    known = {full, *(p.lower() for p in parts)}
    words = set(spoken.split())
    return spoken in known or (bool(words) and words <= set(full.split()))


def display_name(employee) -> str:
    """The name shown on a Confirm card, from the database record."""
    full = getattr(employee, "full_name", None)
    if full:
        return full
    parts = [getattr(employee, "first_name", None), getattr(employee, "last_name", None)]
    return " ".join(p for p in parts if p) or "this employee"
