"""Pydantic schemas for the AI Support Copilot API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

MAX_DOCUMENT_CHARS = 1_000_000


def _reject_surrogates(value: str) -> str:
    """JSON allows unpaired surrogate escapes ("\\ud800") that cannot be
    UTF-8 encoded; reject them instead of failing later in hashing."""
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ValueError("must be valid Unicode text") from None
    return value


class TenantOut(BaseModel):
    id: int
    name: str
    slug: str


class UserOut(BaseModel):
    id: int
    username: str
    role: str
    tenant: TenantOut


class RegisterIn(BaseModel):
    tenant_name: str = Field(min_length=1, max_length=100)
    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def _password_encodable(cls, value: str) -> str:
        return _reject_surrogates(value)


class LoginIn(BaseModel):
    username: str
    password: str


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)
    role: Literal["admin", "agent"] = "agent"

    @field_validator("password")
    @classmethod
    def _password_encodable(cls, value: str) -> str:
        return _reject_surrogates(value)


class UserSummary(BaseModel):
    id: int
    username: str
    role: str
    created_at: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - the OAuth token type, not a secret


class DocumentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=MAX_DOCUMENT_CHARS)
    source: str = Field(default="manual", max_length=100)

    @field_validator("title", "content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class ChunkOut(BaseModel):
    index: int
    text: str
    heading: str
    char_start: int
    char_end: int
    word_count: int


class DocumentOut(BaseModel):
    id: int
    title: str
    source: str
    char_count: int
    chunk_count: int
    created_at: str


class DocumentDetail(DocumentOut):
    chunks: list[ChunkOut]


class PagedDocuments(BaseModel):
    items: list[DocumentOut]
    total: int
    page: int
    page_size: int
    pages: int = Field(description="Total number of pages at this page_size")


MAX_QUESTION_CHARS = 2000


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    conversation_id: int | None = None
    # Widget visitors continue a conversation with the visitor token they
    # got when it was created (ignored for signed-in users).
    visitor_token: str | None = Field(default=None, max_length=100)
    top_k: int = Field(default=3, ge=1, le=10)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class CitationOut(BaseModel):
    document_id: int
    document_title: str
    chunk_index: int
    heading: str
    char_start: int
    char_end: int
    excerpt: str
    score: float
    matched_terms: list[str]


class ChatOut(BaseModel):
    conversation_id: int
    answer: str
    citations: list[CitationOut]
    needs_human: bool
    top_score: float
    # "extractive" (quoted sentences) or "generated" (optional LLM step,
    # citation-checked against the retrieved chunks).
    answer_mode: str = "extractive"
    # Only on the first reply of a new widget conversation: the secret the
    # visitor must send (with conversation_id) to continue it.
    visitor_token: str | None = None


class MessageOut(BaseModel):
    id: int
    role: str
    content: str
    needs_human: bool
    created_at: str


class ConversationOut(BaseModel):
    id: int
    title: str
    message_count: int
    created_at: str
    channel: str = "app"  # "app" (signed-in user) or "widget" (public widget key)


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class PagedConversations(BaseModel):
    items: list[ConversationOut]
    total: int
    page: int
    page_size: int
    pages: int = Field(description="Total number of pages at this page_size")


# --- Public widget key ----------------------------------------------------

MAX_WIDGET_ORIGINS = 20


class WidgetOriginsIn(BaseModel):
    allowed_origins: list[str] = Field(default_factory=list, max_length=MAX_WIDGET_ORIGINS)


class WidgetKeyIn(BaseModel):
    # None keeps the current allowlist when rotating.
    allowed_origins: list[str] | None = Field(default=None, max_length=MAX_WIDGET_ORIGINS)


class WidgetKeyInfo(BaseModel):
    configured: bool
    key_prefix: str | None = None
    created_at: str | None = None
    allowed_origins: list[str]


class WidgetKeyCreated(WidgetKeyInfo):
    key: str  # shown once; only a hash is stored


# --- Analytics ------------------------------------------------------------


class DailyPoint(BaseModel):
    date: str
    questions: int
    answered: int
    handed_off: int


class TopDocument(BaseModel):
    document_id: int
    document_title: str
    citations: int


class HandoffItem(BaseModel):
    question: str
    conversation_id: int
    created_at: str


class AnalyticsSummary(BaseModel):
    days: int
    total_questions: int
    total_conversations: int
    answered: int
    handed_off: int
    handoff_rate: float
    avg_questions_per_conversation: float
    avg_citation_score: float | None
    daily: list[DailyPoint]
    top_documents: list[TopDocument]
    recent_handoffs: list[HandoffItem]


# --- Errors (see app/errors.py) --------------------------------------------


class FieldError(BaseModel):
    field: str = Field(description="Dotted location of the invalid input, e.g. body.question")
    message: str


class ErrorInfo(BaseModel):
    code: str = Field(
        description="Stable machine-readable code derived from the status: bad_request,"
        " unauthorized, forbidden, not_found, conflict, validation_error, rate_limited,"
        " internal_error",
        examples=["not_found"],
    )
    message: str = Field(examples=["document not found"])
    request_id: str | None = Field(
        default=None, description="Same value as the X-Request-ID response header"
    )
    fields: list[FieldError] | None = Field(
        default=None, description="Only on validation_error: one entry per invalid input"
    )


class ErrorOut(BaseModel):
    detail: str | list[dict] = Field(
        description="FastAPI's own error detail, kept for backward compatibility"
    )
    error: ErrorInfo
