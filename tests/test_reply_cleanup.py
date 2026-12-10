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


def test_internal_ids_are_removed_from_replies():
    from services.ai.reply_cleanup import strip_closing_offer

    reply = (
        "No, it is already approved.\n\n"
        "| Leave Request Code | Start Date | Status |\n"
        "|---|---|---|\n"
        "| 7592f9ab-7451-471b-b371-7b68f869f426 | 9 Dec 2026 | Approved |\n\n"
        "- **Leave Request Code:** 1d308363-7bb6-4545-aa0d-be47351d94b0\n"
        "- **Status:** Approved"
    )
    cleaned = strip_closing_offer(reply)
    assert "7592f9ab" not in cleaned and "1d308363" not in cleaned and "Code" not in cleaned
    assert "| Start Date | Status |" in cleaned and "| 9 Dec 2026 | Approved |" in cleaned
    assert "- **Status:** Approved" in cleaned


# ---- policy document links (the chat turns plain paths into the policy card's buttons) -------

_POLICY = "/api/1.0/leaves/policy-documents/nucleus-3613a648-adc6-40d2-9c30-028241566979"


def test_markdown_policy_links_become_plain_paths_with_a_sentence():
    """Reported reply: only Markdown links, which rendered as "[View policy document](".
    """
    reply = f"[View policy document]({_POLICY}/file)\n[Download policy document]({_POLICY}/download)"
    cleaned = strip_closing_offer(reply)
    assert "[" not in cleaned and "](" not in cleaned
    assert cleaned.startswith("Here is the company HR policy document. You can view the original policy")
    assert cleaned.endswith(f"{_POLICY}/file\n{_POLICY}/download")


def test_label_lines_and_autolinks_are_tidied_and_prose_is_kept():
    reply = f"Here is the HR policy.\n- View: [open]({_POLICY}/file)\n- Download: <{_POLICY}/download>"
    assert strip_closing_offer(reply) == f"Here is the HR policy.\n\n{_POLICY}/file\n{_POLICY}/download"


def test_plain_policy_paths_and_other_replies_are_unchanged():
    plain = f"Here is the company HR policy.\n\n{_POLICY}/file\n{_POLICY}/download"
    assert strip_closing_offer(plain) == plain
    assert strip_closing_offer("Your leave balance is 12 days.") == "Your leave balance is 12 days."


def test_prompt_asks_for_plain_paths_and_no_path_on_error():
    from services.ai.graph import SYSTEM_PROMPT

    assert "never inside a Markdown link" in SYSTEM_PROMPT
    assert "write no path" in SYSTEM_PROMPT
