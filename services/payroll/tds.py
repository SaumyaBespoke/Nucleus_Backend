"""Shared helpers for case-insensitive payroll TDS line matching."""

from sqlalchemy import func


def tds_line_filter(line_key_column):
    """Match TDS line keys regardless of their stored letter case."""
    return func.lower(line_key_column) == "tds"
