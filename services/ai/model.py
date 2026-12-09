"""Provider-independent chat model factory for the Nucleus assistant.

OpenAI is the initial provider. The graph and tools depend only on the
LangChain chat-model methods ``bind_tools`` and ``invoke``.
"""

import json
import logging
import os
from contextvars import ContextVar
import sys
import types

from fastapi import HTTPException

logger = logging.getLogger(__name__)


class ModelConfigurationError(Exception):
    """The selected provider is missing a required setting."""


def selected_provider() -> str:
    """Return the configured provider, defaulting to OpenAI."""
    return os.getenv("AI_MODEL_PROVIDER", "openai").strip().lower() or "openai"


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ModelConfigurationError(name)
    return value


def _ensure_jiter_compat() -> None:
    """Make openai importable when the native jiter DLL is blocked.

    Recent ``openai`` wheels import ``jiter`` while constructing ChatOpenAI.
    On some Windows hosts Application Control blocks that native module and
    the assistant fails before any network call. Prefer the real package when
    it loads; otherwise install a small JSON-compatible stub.
    """

    try:
        import jiter  # noqa: F401
        return
    except ImportError:
        pass

    if "jiter" in sys.modules:
        return

    stub = types.ModuleType("jiter")

    def from_json(json_data, /, **_kwargs):
        if isinstance(json_data, memoryview):
            json_data = json_data.tobytes()
        if isinstance(json_data, (bytes, bytearray)):
            json_data = bytes(json_data).decode("utf-8")
        return json.loads(json_data)

    def cache_clear() -> None:
        return None

    def cache_usage() -> int:
        return 0

    class LosslessFloat:
        def __init__(self, json_float: bytes):
            self._json_float = json_float

        def as_decimal(self):
            import decimal

            return decimal.Decimal(self._json_float.decode("utf-8"))

        def __float__(self) -> float:
            return float(self._json_float)

        def __bytes__(self) -> bytes:
            return self._json_float

    stub.from_json = from_json
    stub.cache_clear = cache_clear
    stub.cache_usage = cache_usage
    stub.LosslessFloat = LosslessFloat
    stub.__all__ = ["from_json", "cache_clear", "cache_usage", "LosslessFloat"]
    sys.modules["jiter"] = stub
    logger.warning(
        "native jiter module unavailable; using a pure-Python JSON fallback for OpenAI"
    )


def _env_number(name: str, default: float, minimum: float) -> float:
    try:
        value = float(str(os.getenv(name, "")).strip() or default)
    except ValueError:
        return default
    return max(minimum, value)


def model_timeout_seconds() -> float:
    """Per-call timeout for the AI provider (AI_MODEL_TIMEOUT_SECONDS, default 30)."""
    return _env_number("AI_MODEL_TIMEOUT_SECONDS", 30, 1)


def model_max_retries() -> int:
    """Provider retries per call (AI_MODEL_MAX_RETRIES, default 1; the libraries' own default is 2)."""
    return int(_env_number("AI_MODEL_MAX_RETRIES", 1, 0))


def _build_openai():
    _required("OPENAI_API_KEY")
    model_name = _required("OPENAI_MODEL")
    _ensure_jiter_compat()
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model_name,
        api_key=os.environ["OPENAI_API_KEY"].strip(),
        timeout=effective_timeout(),
        max_retries=model_max_retries(),
        # Tool calls plus a short answer need more than a terse completion budget.
        max_tokens=1200,
    )


def _build_anthropic():
    _required("ANTHROPIC_API_KEY")
    model_name = _required("ANTHROPIC_MODEL")
    from langchain_anthropic import ChatAnthropic

    return ChatAnthropic(
        model=model_name,
        api_key=os.environ["ANTHROPIC_API_KEY"].strip(),
        max_tokens=1200,
        timeout=effective_timeout(),
        max_retries=model_max_retries(),
    )


def _build_google():
    _required("GOOGLE_API_KEY")
    model_name = _required("GEMINI_MODEL")
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=model_name,
        google_api_key=os.environ["GOOGLE_API_KEY"].strip(),
        max_output_tokens=1200,
        timeout=effective_timeout(),
        max_retries=model_max_retries(),
    )


_BUILDERS = {
    "openai": _build_openai,
    "anthropic": _build_anthropic,
    "google": _build_google,
}


# What is left of the current turn's deadline, set by the graph before each model call.
_call_timeout: ContextVar[float | None] = ContextVar("ai_model_call_timeout", default=None)
# A cap passed directly to build_chat_model(timeout=...).
_explicit_timeout: ContextVar[float | None] = ContextVar("ai_model_explicit_timeout", default=None)


def set_call_timeout(seconds: float | None) -> None:
    """Cap the next model call in this request (e.g. to the time left in the turn)."""
    _call_timeout.set(seconds)


def effective_timeout() -> float:
    """AI_MODEL_TIMEOUT_SECONDS, lowered to any explicit cap and the time left in the turn."""
    limit = model_timeout_seconds()
    for cap in (_explicit_timeout.get(), _call_timeout.get()):
        if cap is not None:
            limit = min(limit, cap)
    return max(1.0, limit)


def build_chat_model(timeout: float | None = None):
    """Return a LangChain chat model for the selected provider.

    The call timeout is AI_MODEL_TIMEOUT_SECONDS, lowered to ``timeout`` or to what is
    left of the turn deadline (set_call_timeout), whichever is smallest.
    """
    builder = _BUILDERS.get(selected_provider())
    if builder is None:
        raise HTTPException(status_code=503, detail="AI assistant is unavailable")
    token = _explicit_timeout.set(timeout)
    try:
        model = builder()
    except ModelConfigurationError:
        raise HTTPException(status_code=503, detail="AI assistant is unavailable")
    finally:
        _explicit_timeout.reset(token)
    if not callable(getattr(model, "bind_tools", None)) or not callable(getattr(model, "invoke", None)):
        raise HTTPException(status_code=503, detail="AI assistant is unavailable")
    return model
