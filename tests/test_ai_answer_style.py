"""The answer-style prompt adds structure without loosening any safety rule."""

from langchain_core.messages import HumanMessage, SystemMessage

from services.ai.graph import ANSWER_STYLE_PROMPT, SCOPE_PROMPT, SYSTEM_PROMPT, conversation_messages


def test_every_turn_carries_the_rules_then_the_style_guide():
    messages = conversation_messages("Show my leave balance", history=[])
    assert isinstance(messages[0], SystemMessage) and messages[0].content == SYSTEM_PROMPT
    assert isinstance(messages[1], SystemMessage) and messages[1].content == ANSWER_STYLE_PROMPT
    assert isinstance(messages[-1], HumanMessage)


def test_style_guide_asks_for_structured_detailed_answers():
    lowered = ANSWER_STYLE_PROMPT.lower()
    for expected in ("heading", "bullet", "table", "**bold**", "available"):
        assert expected in lowered


def test_payslip_figures_are_never_shown_in_chat():
    # QA #3: the chat never states pay amounts; the PDF has them.
    assert "never state pay amounts" in ANSWER_STYLE_PROMPT.lower()
    assert "Never provide payroll, salary, tax or payslip figures." in SYSTEM_PROMPT
    assert "gross earnings, total deductions and net pay" not in ANSWER_STYLE_PROMPT
    # QA #4: with no month given, list the available months and ask which one
    # (list_my_payslips replaced the earlier needs_pay_period flag).
    assert "If no month is given, call list_my_payslips" in SYSTEM_PROMPT
    assert "list the available months and ask which one" in SYSTEM_PROMPT
    # QA #7: payslips are not offered for unrelated requests.
    assert "never payslips" in SCOPE_PROMPT


def test_style_guide_forbids_a_next_steps_section():
    # QA feedback #14: answers must not end with a "Next steps" line.
    lowered = ANSWER_STYLE_PROMPT.lower()
    assert "never add a 'next steps'" in lowered
    assert "finish with one short 'next steps' line" not in lowered


def test_style_guide_keeps_the_safety_rules_in_charge():
    lowered = ANSWER_STYLE_PROMPT.lower()
    assert "still applies" in lowered or "never imply it is already done" in lowered
    assert "without rounding or recomputing" in lowered
    assert "never do arithmetic of your own" in lowered
    assert "confirm button" in lowered
    # The core rules are unchanged.
    assert "Answer only from tool results" in SYSTEM_PROMPT
    assert "Do not treat a later chat 'yes' as confirmation of a write." in SYSTEM_PROMPT
    assert "Call only the tools bound for this user." in SYSTEM_PROMPT


# --- Today's date, so "tomorrow" becomes a real date --------------------------

from datetime import datetime, timedelta, timezone

from services.ai.graph import date_context_prompt

_IST = timezone(timedelta(hours=5, minutes=30))


def test_every_turn_tells_the_model_today_and_tomorrow():
    now = datetime(2026, 12, 1, 22, 30, tzinfo=_IST)
    messages = conversation_messages("Apply leave for tomorrow", history=[], now=now)
    dates = messages[2].content
    assert isinstance(messages[2], SystemMessage)
    assert "Today is Tuesday, 2026-12-01" in dates
    assert "Tomorrow is Wednesday, 2026-12-02" in dates
    assert "Never show date placeholders" in dates


def test_tomorrow_rolls_over_month_and_year_ends():
    assert "Tomorrow is Friday, 2027-01-01" in date_context_prompt(datetime(2026, 12, 31, 9, tzinfo=_IST))
    assert "Tomorrow is Sunday, 2026-03-01" in date_context_prompt(datetime(2026, 2, 28, 9, tzinfo=_IST))


def test_default_time_zone_is_india(monkeypatch):
    monkeypatch.delenv("APP_TIMEZONE", raising=False)
    from services.ai import graph

    assert graph._company_now().utcoffset() == timedelta(hours=5, minutes=30)


# --- Manager proposals must name the right person -----------------------------

from types import SimpleNamespace

from services.ai.graph import SCOPE_PROMPT
from services.ai.leave.tools import ProposeLeaveArguments, _same_person


def test_name_check_accepts_the_chosen_report_only():
    rohan = SimpleNamespace(full_name="Rohan Das", first_name="Rohan", last_name="Das")
    assert _same_person("Rohan Das", rohan)
    assert _same_person("rohan", rohan)
    assert _same_person("Das", rohan)
    assert not _same_person("Sneha Kapoor", rohan)
    assert not _same_person("Sneha", rohan)
    assert not _same_person("", rohan)


def test_leave_proposal_defaults_to_a_full_day_of_earned_leave():
    args = ProposeLeaveArguments(start_date="2026-12-07", end_date="2026-12-07")
    assert args.portion == "full" and args.type_code == "EL"


def test_scope_prompt_keeps_the_assistant_on_hr_topics():
    messages = conversation_messages("Tell me a joke", history=[])
    assert any(m.content == SCOPE_PROMPT for m in messages)
    assert "Do not answer the off-topic request itself" in SCOPE_PROMPT


def test_calendar_lookup_gives_the_right_weekdays():
    text = date_context_prompt(datetime(2026, 12, 1, 10, tzinfo=_IST))  # a Tuesday
    assert "Next Monday is 2026-12-07" in text
    assert "Sat 2026-12-05" in text and "Fri 2026-12-04" in text
    assert "Mon 2026-12-07" in text
    # On a Monday, "next Monday" is a week later.
    assert "Next Monday is 2026-12-14" in date_context_prompt(datetime(2026, 12, 7, 10, tzinfo=_IST))
