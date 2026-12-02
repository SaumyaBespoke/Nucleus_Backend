"""QA #14: trailing 'let me know / feel free to ask' offers are removed in code."""

from services.ai.graph import final_text
from services.ai.reply_cleanup import strip_closing_offer
from langchain_core.messages import AIMessage


def test_removes_trailing_offer_sentences_seen_in_live_qa():
    live = [
        ("Both payroll runs are fully published. If you need more details or actions on these runs, feel free to ask!",
         "Both payroll runs are fully published."),
        ("There are no payslips pending publication. If you need assistance with anything else related to payroll "
         "or payslips, please let me know!", "There are no payslips pending publication."),
        ("You have **18** earned leaves. If you need more details or wish to apply for leave, feel free to ask!",
         "You have **18** earned leaves."),
        ("Here is your balance.\n\nLet me know if you'd like to proceed with any of these options!",
         "Here is your balance."),
    ]
    for raw, expected in live:
        assert strip_closing_offer(raw) == expected


def test_drops_a_next_steps_section():
    raw = "Your leave is approved.\n\n### Next steps\n- Ask for your balance\n- Apply for more leave"
    assert strip_closing_offer(raw) == "Your leave is approved."


def test_keeps_real_instructions_and_referrals():
    for text in (
        "I have prepared the leave request. Please press the Confirm button on the card.",
        "The PDF is not available yet. Please contact HR (Payroll Admin) for help.",
        "If you want to cancel it, open Leave Status and press Cancel.",
        "| Month | Status |\n|---|---|\n| November 2026 | Published |",
    ):
        assert strip_closing_offer(text) == text


def test_never_empties_a_reply():
    assert strip_closing_offer("Feel free to ask me anything about HR!") == "Feel free to ask me anything about HR!"
    assert strip_closing_offer("") == ""


def test_final_text_applies_the_cleanup():
    reply = AIMessage(content="You have 2 payslips. Let me know if you need anything else!")
    assert final_text([reply]) == "You have 2 payslips."
