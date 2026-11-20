"""Payslip assistant request and response contracts."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

HISTORY_LIMIT = 12


class PayslipChatTurn(BaseModel):
    """One message already visible in the chat window."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=4000)

    @field_validator("text")
    @classmethod
    def text_must_contain_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("text must be a non-empty string")
        return stripped


class PayslipChatRequest(BaseModel):
    """The current message plus the turns already on screen."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    history: list[PayslipChatTurn] = Field(default_factory=list)

    @field_validator("message")
    @classmethod
    def message_must_contain_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("message must be a non-empty string")
        return stripped

    @field_validator("history")
    @classmethod
    def keep_latest_turns(cls, value: list[PayslipChatTurn]) -> list[PayslipChatTurn]:
        return value[-HISTORY_LIMIT:]


class PayslipChatResponse(BaseModel):
    """Chat result. View and download are offered only by their own labels."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1)
    intent: Literal["download_payslip", "view_payslip"] | None = None
    download_label: str | None = None
    view_label: str | None = None

    @model_validator(mode="after")
    def intent_matches_labels(self):
        download = isinstance(self.download_label, str) and bool(self.download_label.strip())
        view = isinstance(self.view_label, str) and bool(self.view_label.strip())
        if (self.download_label is not None) != download or (self.view_label is not None) != view:
            raise ValueError("action labels must be non-empty when set")
        if self.intent == "download_payslip" and not download:
            raise ValueError("download intent requires download_label")
        if self.intent == "view_payslip" and not view:
            raise ValueError("view intent requires view_label")
        if self.intent is None and (download or view):
            raise ValueError("an action label requires an intent")
        return self
