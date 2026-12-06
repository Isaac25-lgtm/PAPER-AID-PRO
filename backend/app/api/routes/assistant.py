"""The AI assistant (chatbot). Conversations are private to their owner and removed with the account.

Sending a message needs the AI provider (DeepSeek) and the AI cohort: 503 AI_NOT_CONFIGURED or 403
AI_NOT_ENABLED_FOR_ACCOUNT otherwise."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.api.deps import DB, AppSettings
from app.db.models import AssistantConversation, User
from app.errors import AINotConfigured, AINotEnabledForAccount, NotFound
from app.security.auth import VerifiedUser, ai_allowed_for
from app.security.rate_limit import enforce_rate_limit
from app.services import assistant
from app.services.ai.providers import llm_available

router = APIRouter(prefix="/assistant", tags=["assistant"])


class StatusOut(BaseModel):
    ai: bool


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
    created_at: datetime

    model_config = {"from_attributes": True}


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


class ExchangeOut(BaseModel):
    reply: MessageOut
    conversation: ConversationOut


async def _owned(db: DB, conversation_id: uuid.UUID, user: User) -> AssistantConversation:
    conversation = await db.get(AssistantConversation, conversation_id)
    if conversation is None or conversation.user_id != user.id:
        raise NotFound("Conversation not found.")
    return conversation


@router.get("/status", response_model=StatusOut)
async def status(user: VerifiedUser) -> StatusOut:
    return StatusOut(ai=llm_available() and ai_allowed_for(user))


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
    if not llm_available():
        raise AINotConfigured(assistant.FEATURE)
    if not ai_allowed_for(user):
        raise AINotEnabledForAccount()
    conversation = await _owned(db, conversation_id, user)
    await enforce_rate_limit(
        db, key=f"ai:{user.id}", limit=settings.rate_limit_ai_per_min, window_seconds=60, action="AI requests"
    )
    message = await assistant.reply(db, user, conversation, body.content.strip())
    await db.refresh(conversation)
    return ExchangeOut(
        reply=MessageOut.model_validate(message), conversation=ConversationOut.model_validate(conversation)
    )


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
