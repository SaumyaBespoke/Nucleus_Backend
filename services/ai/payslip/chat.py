"""Payslip view/download intent signals shared with the unified AI assistant.

These helpers emit stable intent strings. Payroll tools resolve the owned
published payslip and may record a structured chat action. They never receive
payslip bytes, Drive file ids, or credential material.
"""

from langchain_core.tools import tool

DOWNLOAD_INTENT = "download_payslip"
VIEW_INTENT = "view_payslip"
DOWNLOAD_SIGNAL = "download_requested"
VIEW_SIGNAL = "view_requested"


@tool
def view_payslip() -> str:
    """Signal that the signed-in member asked to view their payslip document."""
    return VIEW_SIGNAL


@tool
def download_payslip() -> str:
    """Signal that the signed-in member asked to download their payslip document."""
    return DOWNLOAD_SIGNAL


PAYSLIP_TOOLS = (view_payslip, download_payslip)
