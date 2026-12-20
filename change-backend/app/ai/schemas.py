from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field
from typing import Literal

class ChatRequest(BaseModel):
    message: str = Field(max_length=4000)
    conversation_id: UUID | None = None
    idempotency_key: UUID | None = None
    # Device IANA timezone for this request. When valid it wins over the
    # stored zone so travel never schedules against a stale one; when
    # missing or invalid the stored zone (then Lagos) applies.
    timezone: str | None = Field(default=None, max_length=64)


class GeminiTtsRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    language_mode: Literal["english", "pidgin", "follow-me"] = "english"


class GeminiTtsResponse(BaseModel):
    audio_base64: str
    model: str
    voice: str
    locale: str
    duration_ms: int


class GeminiTtsStreamTicket(BaseModel):
    stream_path: str
    model: str
    voice: str


class SuggestedAction(BaseModel):
    type: str  # "open_task" | "navigate" | "suggest_breakdown"
    label: str
    task_id: str | None = None
    screen: str | None = None


class MemorySource(BaseModel):
    id: str
    source_type: str
    kind: str
    date: str
    snippet: str


class ChatResponse(BaseModel):
    intent: str
    message: str
    suggested_actions: list[SuggestedAction] = []
    conversation_id: UUID | None = None
    pending_action_id: str | None = None
    pending_action_summary: str | None = None
    pending_action_kind: str | None = None
    resolved_action_id: str | None = None
    resolved_action_status: str | None = None
    resolved_task_id: str | None = None
    resolved_title: str | None = None
    resolved_reminder_time: str | None = None
    resolved_priority_reminder: bool | None = None
    idempotent_replay: bool = Field(default=False, exclude=True)
    memory_sources: list[MemorySource] = Field(default_factory=list)


class ConversationSummary(BaseModel):
    id: UUID
    title: str
    updated_at: datetime


class ConversationTurn(BaseModel):
    id: UUID
    question: str
    response: str
    intent: str | None
    created_at: datetime | None
    pending_action_id: str | None = None
    resolved_action_id: str | None = None
    resolved_action_status: str | None = None


class ConversationDetail(ConversationSummary):
    messages: list[ConversationTurn]
    has_more: bool = False
    next_cursor: UUID | None = None


class PendingActionSummary(BaseModel):
    id: str
    summary: str
    expires_at: datetime
    status: str
    tool_name: str
    result_title: str | None = None
