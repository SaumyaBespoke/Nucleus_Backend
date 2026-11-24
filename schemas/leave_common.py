"""Exact decimal values for leave API bodies and responses.

JSON numbers are rejected. A decimal string keeps the scale the client sent,
and responses emit normalized decimal strings.
"""

from decimal import Decimal, InvalidOperation
from typing import Annotated
from utils.decimal_formatting import format_quantity

from pydantic import BeforeValidator, PlainSerializer


def _quantity(value: object) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("quantity must be an exact decimal string")
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, int):
        parsed = Decimal(value)
    elif isinstance(value, str):
        try:
            parsed = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("quantity must be an exact decimal string") from exc
    else:
        raise ValueError("quantity must be an exact decimal string")
    if not parsed.is_finite():
        raise ValueError("quantity must be an exact decimal string")
    return parsed


Quantity = Annotated[
    Decimal,
    BeforeValidator(_quantity),
    PlainSerializer(format_quantity, return_type=str, when_used="json"),
]
