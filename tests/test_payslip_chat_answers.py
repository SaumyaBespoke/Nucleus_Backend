"""Payslip answers in chat: plain 'not available' sentences and no fake buttons (QA 07-Dec)."""

from services.ai.payslip.availability import NONE_AT_ALL, month_name, not_available
from services.ai.reply_cleanup import strip_closing_offer


def test_not_available_sentences():
    assert NONE_AT_ALL == "No payslip is available for you yet."
    assert not_available("2026-10") == "No payslip is available for October 2026."
    assert not_available(None) == NONE_AT_ALL
    assert month_name("2026-11") == "November 2026"


def test_fake_download_links_are_removed():
    reply = "Your latest payslip for **November 2026** is ready. You can download it using the button below.  [Download payslip](#)"
    assert strip_closing_offer(reply) == (
        "Your latest payslip for **November 2026** is ready. You can download it using the button below."
    )
    assert "[" not in strip_closing_offer("Ready.\n\n[View payslip]")
