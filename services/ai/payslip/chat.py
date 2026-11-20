"""Answer payslip questions and offer view or download when asked.

The model never receives payslip bytes, Drive file ids, or credential material.
The tools record view or download intent and do not read a file.
Questions that are not about a payslip are refused before the model is called.
"""

import logging
import os
import re

from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from schemas.ai.payslip import HISTORY_LIMIT, PayslipChatResponse

logger = logging.getLogger("nucleus.payslip_ai")

DOWNLOAD_INTENT = "download_payslip"
VIEW_INTENT = "view_payslip"
DOWNLOAD_LABEL = "Download payslip"
VIEW_LABEL = "View payslip"
DOWNLOAD_SIGNAL = "download_requested"
VIEW_SIGNAL = "view_requested"
READY_MESSAGE = "Your payslip is ready to download."
VIEW_READY_MESSAGE = "Your payslip is ready to view."
BOTH_READY_MESSAGE = "Your payslip is ready to view or download."
SCOPE_MESSAGE = "I can only answer questions about your payslip, or help you view or download it."

_PAYSLIP = re.compile(r"\b(pay[\s-]?slips?|salary[\s-]?slips?)\b", re.IGNORECASE)
_VIEW = re.compile(r"\b(view|show|see|open|read|display)\b", re.IGNORECASE)
_DOWNLOAD = re.compile(r"\b(download|save|get)\b", re.IGNORECASE)
_QUESTION = re.compile(
    r"\?|\b(what|when|why|how|which|who|where|can|could|does|do|is|are|explain|mean|tell)\b",
    re.IGNORECASE,
)
_OFF_TOPIC = re.compile(
    r"\b(leave|attendance|holiday|holidays|profile|policy|policies|recruit|performance|joke)\b",
    re.IGNORECASE,
)
_CONFIRM = re.compile(
    r"^(yes|yeah|yep|yup|ok|okay|sure|please|do it|go ahead|download it|view it)"
    r",?(\s+(please|download( it)?|view( it)?|do it|go ahead))?[.!\s]*$",
    re.IGNORECASE,
)

_SYSTEM_PROMPT = (
    "You are the payslip assistant for the signed-in employee. "
    "Answer questions about their payslip, including what it contains and how to view or download it. "
    "Call view_payslip when they ask to view, show, see, or open their payslip. "
    "Call download_payslip when they ask to download, save, or get the file. "
    "Do not call either tool for a question that does not ask to open or download the file. "
    "You have no payroll records and no file contents. "
    "Do not invent pay amounts, dates, deductions, or file links. "
    "If a question needs a figure from the payslip, say that you cannot see those figures and that they can view the payslip. "
    "Do not answer greetings, vague questions, or topics other than the payslip. "
    f"For anything outside the payslip, say only: {SCOPE_MESSAGE}"
)


@tool
def view_payslip() -> str:
    """Use this when the signed-in employee asks to view, show, see, or open their payslip.

    Takes no arguments. Does not retrieve a file.
    """
    return VIEW_SIGNAL


@tool
def download_payslip() -> str:
    """Use this when the signed-in employee asks to download, save, or get their payslip file.

    Takes no arguments. Does not retrieve a file.
    """
    return DOWNLOAD_SIGNAL


PAYSLIP_TOOLS = (view_payslip, download_payslip)


def _turn_role(turn) -> str:
    role = turn.role if hasattr(turn, "role") else turn["role"]
    return role if isinstance(role, str) else ""


def _turn_text(turn) -> str:
    text = turn.text if hasattr(turn, "text") else turn["text"]
    return text if isinstance(text, str) else ""


def _previous_assistant_text(history) -> str:
    if not history:
        return ""
    previous = list(history)[-1]
    if _turn_role(previous) != "assistant":
        return ""
    return _turn_text(previous)


def payslip_turn_is_in_scope(user_message: str, history=None) -> bool:
    """Return whether this turn is about the employee's payslip.

    A payslip question is in scope. A short confirmation is in scope only after
    the assistant has already talked about the payslip. Greetings and other
    topics never reach the model.
    """
    text = " ".join(user_message.split())
    if _PAYSLIP.search(text):
        return True
    previous = _previous_assistant_text(history)
    if not previous or not _PAYSLIP.search(previous):
        return False
    if _OFF_TOPIC.search(text):
        return False
    return _CONFIRM.match(text) is not None or _QUESTION.search(text) is not None


def payslip_actions(user_message: str, history=None) -> set[str]:
    """Return the view and download actions the employee explicitly asked for."""
    text = " ".join(user_message.split())
    actions: set[str] = set()
    if _VIEW.search(text):
        actions.add("view")
    if _DOWNLOAD.search(text):
        actions.add("download")
    if actions or not _CONFIRM.match(text):
        return actions
    previous = _previous_assistant_text(history).casefold()
    if "view" in previous:
        actions.add("view")
    if "download" in previous:
        actions.add("download")
    return actions


def payslip_chat_messages(user_message: str, history=None) -> list:
    """Build the system prompt, the current window, and the new message.

    History is conversation text only. A prior download is not replayed as a tool call,
    and no turn is allowed to replace the system prompt.
    """
    messages = [SystemMessage(content=_SYSTEM_PROMPT)]
    for turn in list(history or [])[-HISTORY_LIMIT:]:
        text = _turn_text(turn)
        role = _turn_role(turn)
        if role == "assistant":
            messages.append(AIMessage(content=text))
        elif role == "user":
            messages.append(HumanMessage(content=text))
    messages.append(HumanMessage(content=user_message))
    return messages


def _require_model_settings() -> tuple[str, str]:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    model_name = os.getenv("OPENAI_MODEL", "").strip()
    if not api_key or not model_name:
        raise HTTPException(status_code=503, detail="Payslip assistant is unavailable")
    return api_key, model_name


def _bound_model():
    names = {tool.name for tool in PAYSLIP_TOOLS}
    if names != {VIEW_INTENT, DOWNLOAD_INTENT}:
        raise HTTPException(status_code=503, detail="Payslip assistant is unavailable")
    api_key, model_name = _require_model_settings()
    # Some current models reject an explicit temperature. Use the model default.
    model = ChatOpenAI(
        model=model_name,
        api_key=api_key,
        timeout=30,
        max_tokens=400,
    )
    return model.bind_tools(list(PAYSLIP_TOOLS))


def _call_name(call) -> str | None:
    if isinstance(call, dict):
        name = call.get("name")
        if isinstance(name, str):
            return name
        function = call.get("function")
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            return function["name"]
        return None
    name = getattr(call, "name", None)
    return name if isinstance(name, str) else None


def _tool_names(result) -> list[str]:
    names: list[str] = []
    for call in getattr(result, "tool_calls", None) or []:
        name = _call_name(call)
        if name:
            names.append(name)
    additional = getattr(result, "additional_kwargs", None) or {}
    function_call = additional.get("function_call")
    if isinstance(function_call, dict):
        name = _call_name(function_call)
        if name:
            names.append(name)
    for call in additional.get("tool_calls") or []:
        name = _call_name(call)
        if name:
            names.append(name)
    content = getattr(result, "content", None)
    if isinstance(content, list):
        for block in content:
            name = _call_name(block)
            if name:
                names.append(name)
    return names


def _message_text(result) -> str:
    content = getattr(result, "content", "")
    if isinstance(content, str):
        text = content.strip()
        return "" if text in {DOWNLOAD_SIGNAL, VIEW_SIGNAL} else text
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            text = block.strip()
        elif isinstance(block, dict) and isinstance(block.get("text"), str):
            text = block["text"].strip()
        else:
            continue
        if text and text not in {DOWNLOAD_SIGNAL, VIEW_SIGNAL}:
            parts.append(text)
    return "\n".join(parts).strip()


def _out_of_scope() -> PayslipChatResponse:
    return PayslipChatResponse(message=SCOPE_MESSAGE, intent=None, download_label=None)


def _ready_message(actions: set[str]) -> str:
    if actions == {"view", "download"}:
        return BOTH_READY_MESSAGE
    if "view" in actions:
        return VIEW_READY_MESSAGE
    return READY_MESSAGE


def _action_response(message: str, actions: set[str]) -> PayslipChatResponse:
    view = "view" in actions
    download = "download" in actions
    if view:
        if view_payslip.invoke({}) != VIEW_SIGNAL:
            raise HTTPException(status_code=503, detail="Payslip assistant is unavailable")
    if download:
        if download_payslip.invoke({}) != DOWNLOAD_SIGNAL:
            raise HTTPException(status_code=503, detail="Payslip assistant is unavailable")
    intent = VIEW_INTENT if view else DOWNLOAD_INTENT if download else None
    return PayslipChatResponse(
        message=message,
        intent=intent,
        view_label=VIEW_LABEL if view else None,
        download_label=DOWNLOAD_LABEL if download else None,
    )


def interpret_payslip_reply(result, user_message: str = "", history=None) -> PayslipChatResponse:
    """Map a model result to the public chat contract.

    View and download are offered only when the employee's own words ask for them.
    The tools are then run with an empty argument set so model-supplied arguments
    cannot select a file. An out-of-scope answer is replaced with the scope message.
    """
    if not payslip_turn_is_in_scope(user_message, history):
        return _out_of_scope()
    actions = payslip_actions(user_message, history)
    text = _message_text(result)
    if actions and not _QUESTION.search(" ".join(user_message.split())):
        return _action_response(_ready_message(actions), actions)
    if not text:
        text = _ready_message(actions) if actions else SCOPE_MESSAGE
    if actions:
        return _action_response(text, actions)
    return PayslipChatResponse(message=text, intent=None, download_label=None, view_label=None)


def reply_to_payslip_message(user_message: str, history=None) -> PayslipChatResponse:
    """Send one in-scope payslip request and the current window to OpenAI."""
    if not payslip_turn_is_in_scope(user_message, history):
        return _out_of_scope()
    try:
        runnable = _bound_model()
        result = runnable.invoke(payslip_chat_messages(user_message, history))
        return interpret_payslip_reply(result, user_message, history)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Payslip model request failed")
        raise HTTPException(status_code=503, detail="Payslip assistant is unavailable")
