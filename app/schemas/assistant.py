from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class AssistantRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    # Kept for backwards compatibility with older API clients. When a session
    # exists, the server-side transcript is authoritative and this is ignored.
    history: list[ChatTurn] = Field(default_factory=list, max_length=12)
    branch_id: str | None = None
    session_id: str | None = None


class AssistantResponse(BaseModel):
    reply: str
    model: str
    latency_ms: int = Field(ge=0)
    session_id: str


class AssistantProviderInfo(BaseModel):
    provider: Literal["gemini", "groq", "openai"]
    model: str


class AssistantProviderChange(BaseModel):
    provider: Literal["gemini", "groq", "openai"]


class AssistantProviderStatus(BaseModel):
    provider: Literal["gemini", "groq", "openai"]
    model: str
    available: bool
    detail: str | None = None


class AssistantProvidersInfo(BaseModel):
    selected_provider: Literal["gemini", "groq", "openai"]
    providers: list[AssistantProviderStatus]


class ChatMessage(BaseModel):
    """One persisted turn in a conversation session."""

    message_id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime
    model: str | None = None
    latency_ms: int | None = None


class SessionSummary(BaseModel):
    """Lightweight session record used by the session list."""

    session_id: str
    created_at: datetime
    updated_at: datetime
    message_count: int


class SessionDetail(SessionSummary):
    messages: list[ChatMessage] = Field(default_factory=list)


class SessionList(BaseModel):
    sessions: list[SessionSummary] = Field(default_factory=list)
