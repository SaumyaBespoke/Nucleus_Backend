"""The answer-style prompt adds structure without loosening any safety rule."""

from langchain_core.messages import HumanMessage, SystemMessage

from services.ai.graph import ANSWER_STYLE_PROMPT, SYSTEM_PROMPT, conversation_messages


def test_every_turn_carries_the_rules_then_the_style_guide():
    messages = conversation_messages("Show my leave balance", history=[])
    assert isinstance(messages[0], SystemMessage) and messages[0].content == SYSTEM_PROMPT
    assert isinstance(messages[1], SystemMessage) and messages[1].content == ANSWER_STYLE_PROMPT
    assert isinstance(messages[-1], HumanMessage)


def test_style_guide_asks_for_structured_detailed_answers():
    lowered = ANSWER_STYLE_PROMPT.lower()
    for expected in ("heading", "bullet", "table", "**bold**", "next steps", "net pay", "available"):
        assert expected in lowered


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
