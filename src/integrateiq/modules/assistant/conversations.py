"""Private, expiring snapshots. Never hold database locks across model calls."""

import asyncio
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.infrastructure import telemetry
from integrateiq.modules.assistant import documents, tools
from integrateiq.modules.assistant.models import Conversation
from integrateiq.modules.assistant.router import Write
from integrateiq.modules.executions.service import database_time
from integrateiq.modules.identity.auth import CurrentUser, Session

router = APIRouter(prefix="/api/v1/assistant/conversations", tags=["assistant"])


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=3, max_length=320)
    scope: tools.Scope | None = None
    expected_revision: int = Field(ge=0, le=10, strict=True)

    @field_validator("question")
    @classmethod
    def sanitized(cls, value: str) -> str:
        if documents.SENSITIVE.search(value):
            raise ValueError("Remove sensitive data")
        return value


class Turn(BaseModel):
    question: str
    scope: tools.Scope
    intent: tools.Intent
    answer: tools.Answer
    tokens: int
    asked_at: datetime


class View(BaseModel):
    id: UUID
    expires_at: datetime
    revision: int
    history: list[Turn]


async def purge(db: AsyncSession) -> bool:
    expired = (
        select(Conversation.organization_id, Conversation.user_id, Conversation.id)
        .where(Conversation.expires_at <= func.now())
        .order_by(Conversation.expires_at)
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    return bool(
        await db.scalar(
            delete(Conversation)
            .where(
                tuple_(
                    Conversation.organization_id, Conversation.user_id, Conversation.id
                ).in_(expired)
            )
            .returning(Conversation.id)
            .execution_options(synchronize_session=False)
        )
    )


def enabled(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    if settings.ai_backend == "disabled":
        raise HTTPException(503, "Assistant disabled")
    return settings


async def _load(
    db: AsyncSession, tenant: UUID, actor: UUID, key: UUID, *, lock: bool = False
) -> Conversation:
    query = (
        select(Conversation)
        .filter_by(
            organization_id=tenant,
            user_id=actor,
            id=key,
        )
        .where(Conversation.expires_at > func.clock_timestamp())
        .execution_options(populate_existing=True)
    )
    row = await db.scalar(query.with_for_update() if lock else query)
    if not row:
        raise HTTPException(404, "Conversation unavailable")
    return row


def _view(row: Conversation, corpus: int) -> View:
    history = []
    for entry in row.history:
        turn = Turn.model_validate(entry)
        if entry.get("corpus") != corpus and turn.intent.tool in (
            "search_documentation",
            "get_incident",
        ):
            turn.answer = tools.Answer(missing="References changed. Ask again.")
        history.append(turn)
    return View(
        id=row.id, expires_at=row.expires_at, revision=row.attempts, history=history
    )


@router.post("", status_code=201)
async def start(
    tenant: Write, session: Session, user: CurrentUser, request: Request
) -> View:
    settings = enabled(request)
    await session.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtextextended("chat:" + str(tenant), 0))
        )
    )
    recent = await session.scalar(
        select(func.count())
        .select_from(Conversation)
        .where(
            Conversation.organization_id == tenant,
            Conversation.created_at > func.now() - timedelta(minutes=1),
        )
    )
    if recent and recent >= 5:
        raise HTTPException(429, "Conversation limit reached")
    row = Conversation(
        organization_id=tenant,
        user_id=user.id,
        expires_at=await database_time(session)
        + timedelta(hours=settings.assistant_retention_hours),
    )
    session.add(row)
    await session.commit()
    return _view(row, 0)


@router.get("/{key}")
async def history(
    key: UUID,
    tenant: documents.Read,
    session: Session,
    user: CurrentUser,
    request: Request,
) -> View:
    enabled(request)
    row = await _load(session, tenant, user.id, key)
    return _view(row, await documents.corpus(session, tenant))


@router.post("/{key}/messages")
async def ask(
    key: UUID,
    body: Message,
    tenant: Write,
    session: Session,
    user: CurrentUser,
    request: Request,
) -> View:
    settings = enabled(request)
    actor = user.id
    row = await _load(session, tenant, actor, key, lock=True)
    if row.attempts != body.expected_revision:
        raise HTTPException(409, "Refresh conversation")
    if row.attempts >= 10:
        raise HTTPException(429, "Start a new conversation")
    scope = body.scope or (
        tools.Scope.model_validate(row.history[-1]["scope"])
        if row.history
        else tools.Scope()
    )
    # Charge attempts even on timeout, and fence overlapping completions.
    row.attempts += 1
    revision = row.attempts
    await session.commit()
    try:
        async with asyncio.timeout(15):
            with telemetry.span("ai.route"):
                intent, tokens = await tools.choose(settings, body.question)
            telemetry.count("ai.tokens", tokens)
            row = await _load(session, tenant, actor, key, lock=True)
            if row.attempts != revision:
                raise HTTPException(409, "Refresh conversation")
            corpus = await documents.corpus(session, tenant)
            answer = await tools.lookup(
                session, settings, tenant, actor, intent, scope, body.question
            )
            if len(answer.model_dump_json().encode()) > 16384:
                raise ValueError("Response too large")
            turn = Turn(
                question=body.question,
                scope=scope,
                intent=intent,
                answer=answer,
                tokens=tokens,
                asked_at=await database_time(session),
            )
            row.history = [
                *row.history,
                dict(turn.model_dump(mode="json"), corpus=corpus),
            ]
            result = _view(row, corpus)
            await session.commit()
            return result
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Assistant unavailable") from None
