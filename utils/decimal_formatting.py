"""Exact formatting helpers for decimal values."""

from decimal import Decimal, InvalidOperation


def format_quantity(value: Decimal | int | str) -> str:
    """Format an exact quantity without unnecessary fractional trailing zeros.

    Examples:
        Decimal("1.0000") -> "1"
        Decimal("2.5000") -> "2.5"
        Decimal("1000") -> "1000"

    This function never rounds or converts through float.
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("quantity must be an exact decimal value")

    try:
        decimal_value = value if isinstance(value, Decimal) else Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("quantity must be a valid decimal value") from exc

    if not decimal_value.is_finite():
        raise ValueError("quantity must be finite")

    if decimal_value == 0:
        return "0"

    formatted = format(decimal_value, "f")

    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")

    return formatted
