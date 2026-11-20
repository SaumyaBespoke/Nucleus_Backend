"""Intent-only payslip tools used by the unified AI payroll graph."""

from services.ai.payslip.chat import (
    DOWNLOAD_INTENT,
    DOWNLOAD_SIGNAL,
    VIEW_INTENT,
    VIEW_SIGNAL,
    download_payslip,
    view_payslip,
)


def test_view_and_download_tools_record_intent_only():
    assert view_payslip.name == VIEW_INTENT
    assert download_payslip.name == DOWNLOAD_INTENT
    assert view_payslip.args == {}
    assert download_payslip.args == {}
    assert view_payslip.invoke({}) == VIEW_SIGNAL
    assert download_payslip.invoke({}) == DOWNLOAD_SIGNAL
