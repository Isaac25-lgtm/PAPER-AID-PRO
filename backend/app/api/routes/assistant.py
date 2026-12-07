"""The AI assistant (chatbot). Conversations are private to their owner and removed with the account.

Sending a message needs the feature switch (ASSISTANT_ENABLED, off by default, audit RG25), the AI provider (DeepSeek)
and the AI cohort: 503 AI_FEATURE_OFF / AI_NOT_CONFIGURED or 403 AI_NOT_ENABLED_FOR_ACCOUNT otherwise. A message
carries a client id, so a retried request never asks twice; a conversation answers one message at a time (RG18)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select

from app.api.deps import DB, AppSettings
from app.db.models import AssistantConversation, User
from app.errors import AIFeatureOff, AINotConfigured, AINotEnabledForAccount, NotFound
from app.security.auth import VerifiedUser, ai_allowed_for
from app.security.rate_limit import enforce_rate_limit
from app.services import assistant
from app.services.ai.providers import llm_available

router = APIRouter(prefix="/assistant", tags=["assistant"])


class StatusOut(BaseModel):
    ai: bool
    enabled: bool


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str
    updated_at: datetime

    model_config = {"from_attributes": True}


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    citations: list[dict[str, Any]]
    model: str | None = None  # set on AI-written replies: the interface labels them as AI-generated
    reply_to: uuid.UUID | None = None  # an answer: the question it answers (PA13)
    created_at: datetime

    model_config = {"from_attributes": True}


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    client_id: uuid.UUID | None = None

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Write a message first.")
        return value


class ExchangeOut(BaseModel):
    reply: MessageOut
    conversation: ConversationOut


async def _owned(db: DB, conversation_id: uuid.UUID, user: User, *, lock: bool = False) -> AssistantConversation:
    if lock:
        conversation = await assistant.locked(db, conversation_id)
    else:
        conversation = await db.get(AssistantConversation, conversation_id, populate_existing=True)
    if conversation is None or conversation.user_id != user.id:
        raise NotFound("Conversation not found.")
    return conversation


@router.get("/status", response_model=StatusOut)
async def status(user: VerifiedUser, settings: AppSettings) -> StatusOut:
    enabled = settings.assistant_enabled
    return StatusOut(ai=enabled and llm_available() and ai_allowed_for(user), enabled=enabled)


@router.get("/conversations", response_model=list[ConversationOut])
async def conversations(db: DB, user: VerifiedUser) -> list[AssistantConversation]:
    rows = await db.execute(
        select(AssistantConversation)
        .where(AssistantConversation.user_id == user.id)
        .order_by(AssistantConversation.updated_at.desc())
        .limit(100)
    )
    return list(rows.scalars())


@router.post("/conversations", response_model=ConversationOut, status_code=201)
async def create(db: DB, user: VerifiedUser) -> AssistantConversation:
    conversation = AssistantConversation(user_id=user.id)
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)
    return conversation


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def detail(conversation_id: uuid.UUID, db: DB, user: VerifiedUser) -> ConversationDetail:
    conversation = await _owned(db, conversation_id, user)
    messages = await assistant.history(db, conversation.id)
    return ConversationDetail(
        id=conversation.id,
        title=conversation.title,
        updated_at=conversation.updated_at,
        messages=[MessageOut.model_validate(m) for m in messages],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=ExchangeOut)
async def send(
    conversation_id: uuid.UUID, body: MessageIn, db: DB, user: VerifiedUser, settings: AppSettings
) -> ExchangeOut:
    if not settings.assistant_enabled:
        raise AIFeatureOff(assistant.FEATURE)
    if not llm_available():
        raise AINotConfigured(assistant.FEATURE)
    if not ai_allowed_for(user):
        raise AINotEnabledForAccount()
    await _owned(db, conversation_id, user)
    # Its own allowance: a conversation never uses up the other AI features' requests (RG18).
    await enforce_rate_limit(
        db,
        key=f"assistant:{user.id}",
        limit=settings.rate_limit_assistant_per_min,
        window_seconds=60,
        action="Assistant messages",
    )
    conversation = await _owned(db, conversation_id, user, lock=True)
    asked = await assistant.accept(db, conversation, body.content, body.client_id)
    message = asked.answered
    if message is None:
        try:
            message = await assistant.reply(db, user, conversation_id, asked.question, asked.token)
        except BaseException:
            await assistant.release(db, conversation_id, asked.token)
            raise
    fresh = await _owned(db, conversation_id, user)
    return ExchangeOut(reply=MessageOut.model_validate(message), conversation=ConversationOut.model_validate(fresh))


@router.delete("/conversations/{conversation_id}", status_code=204)
async def remove(conversation_id: uuid.UUID, db: DB, user: VerifiedUser) -> Response:
    await _owned(db, conversation_id, user)
    await db.execute(
        delete(AssistantConversation).where(
            AssistantConversation.id == conversation_id, AssistantConversation.user_id == user.id
        )
    )
    await db.commit()
    return Response(status_code=204)
