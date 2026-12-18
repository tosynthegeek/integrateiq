"""PostgreSQL owns approval, active versions and the searchable plain text."""

import re
from datetime import datetime
from hashlib import sha256
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.modules.assistant.models import Chunk, Document
from integrateiq.modules.audit.models import AuditEvent
from integrateiq.modules.identity.auth import CurrentUser, Session, tenant_access
from integrateiq.modules.identity.permissions import Permission

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])
Read = Annotated[UUID, Depends(tenant_access(Permission.DIAGNOSE))]
Admin = Annotated[
    UUID, Depends(tenant_access(Permission.MANAGE_ORGANIZATION, write=True))
]
SENSITIVE = re.compile(
    r"(?i)bearer\s+\S+|(?:password|secret|api[_ -]?key|token|accountkey)\s*[:=]"
    r"|-----BEGIN .*PRIVATE KEY|[\w.+-]{1,80}@[\w.-]{1,255}\.\w+|https?://\S+[@?]"
    r"|\b(?:sk-|ghp_)[\w-]{12,}|[\x00-\x08\x0b\x0c\x0e-\x1f]"
)


class Approval(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=24576)
    approved: bool

    @model_validator(mode="after")
    def reviewed(self):
        if not self.approved or SENSITIVE.search(self.title + "\n" + self.content):
            raise ValueError("Only reviewed reference text is permitted")
        return self


class Revision(Approval):
    expected_version: int = Field(ge=1, le=2147483646)


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    version: int
    title: str
    parts: int
    approved_at: datetime


class Passage(BaseModel):
    id: str
    title: str
    version: int
    number: int
    content: str


async def corpus(session: AsyncSession, tenant: UUID) -> int:
    # Versions are append-only. Retirement removes chunks, never the version row.
    return int(
        await session.scalar(
            select(func.count() + func.count(Document.retired_at))
            .select_from(Document)
            .where(Document.organization_id == tenant)
        )
        or 0
    )


def passage(row: Chunk, title: str) -> Passage:
    return Passage(
        id=f"doc:{row.document_id}:{row.version}:{row.number}",
        title=title,
        version=row.version,
        number=row.number,
        content=row.content,
    )


def active(tenant: UUID):
    return (
        select(Chunk, Document.title)
        .join(Document)
        .where(Chunk.organization_id == tenant, Document.retired_at.is_(None))
    )


async def search(db: AsyncSession, tenant: UUID, query: str) -> list[Passage]:
    terms = list(dict.fromkeys(re.findall(r"[a-z0-9]{3,40}", query.lower())))[:12]
    if not terms:
        return []
    match = func.to_tsquery("simple", " | ".join(terms))
    rows = await db.execute(
        active(tenant)
        .where(Chunk.terms.bool_op("@@")(match))
        .order_by(
            func.ts_rank(Chunk.terms, match).desc(), Chunk.document_id, Chunk.number
        )
        .limit(4)
    )
    return [passage(row, title) for row, title in rows]


@router.get("")
async def documents(
    tenant: Read,
    session: Session,
    after: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[Summary]:
    query = select(Document).filter_by(organization_id=tenant, retired_at=None)
    if after:
        query = query.where(Document.id > after)
    rows = await session.scalars(query.order_by(Document.id).limit(limit))
    return [Summary.model_validate(row) for row in rows]


@router.get("/search")
async def lookup(
    tenant: Read,
    session: Session,
    q: Annotated[str, Query(min_length=3, max_length=160)],
) -> list[Passage]:
    return await search(session, tenant, q)


async def retire(db: AsyncSession, tenant: UUID, key: UUID, version: int) -> None:
    current = await db.scalar(
        select(Document)
        .filter_by(organization_id=tenant, id=key, retired_at=None)
        .with_for_update()
    )
    if not current:
        raise HTTPException(404, "Document unavailable")
    if current.version != version:
        raise HTTPException(409, "Document version changed")
    current.retired_at = func.now()
    current.indexed = False
    await db.execute(
        delete(Chunk).filter_by(
            organization_id=tenant, document_id=key, version=version
        )
    )
    await db.flush()


async def publish(
    db: AsyncSession,
    tenant: UUID,
    key: UUID,
    version: int,
    body: Approval,
    actor: UUID,
    correlation: UUID,
) -> Summary:
    text = body.content
    parts = [text[i : i + 768] for i in range(0, len(text), 768)]
    doc = Document(
        organization_id=tenant,
        id=key,
        version=version,
        title=body.title,
        approved_by=actor,
        parts=len(parts),
        digest=sha256(text.encode()).hexdigest(),
    )
    db.add(doc)
    await db.flush()
    db.add_all(
        Chunk(
            organization_id=tenant,
            document_id=key,
            version=version,
            number=i,
            content=value,
        )
        for i, value in enumerate(parts, 1)
    )
    db.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=actor,
            action="document.approved",
            entity_type="document",
            entity_id=key,
            changed_fields=["title", "version", "content"],
            correlation_id=correlation,
        )
    )
    result = Summary.model_validate(doc)
    await db.commit()
    return result


@router.post("", status_code=201)
async def create(
    body: Approval, tenant: Admin, user: CurrentUser, session: Session, request: Request
) -> Summary:
    return await publish(
        session, tenant, uuid4(), 1, body, user.id, request.state.correlation_id
    )


@router.put("/{document_id}")
async def revise(
    document_id: UUID,
    body: Revision,
    tenant: Admin,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> Summary:
    await retire(session, tenant, document_id, body.expected_version)
    return await publish(
        session,
        tenant,
        document_id,
        body.expected_version + 1,
        body,
        user.id,
        request.state.correlation_id,
    )


@router.delete("/{document_id}", status_code=204)
async def revoke(
    document_id: UUID,
    expected_version: Annotated[int, Query(ge=1)],
    tenant: Admin,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> None:
    await retire(session, tenant, document_id, expected_version)
    session.add(
        AuditEvent(
            organization_id=tenant,
            actor_id=user.id,
            action="document.revoked",
            entity_type="document",
            entity_id=document_id,
            changed_fields=["retired_at"],
            correlation_id=request.state.correlation_id,
        )
    )
    await session.commit()
