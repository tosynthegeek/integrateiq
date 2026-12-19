"""Managed-identity adapters. Remote search ranks IDs. PostgreSQL supplies the text."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from azure.identity.aio import ManagedIdentityCredential, get_bearer_token_provider
from azure.search.documents.aio import SearchClient
from azure.search.documents.models import VectorizedQuery
from openai import AsyncOpenAI
from pydantic import BaseModel
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrateiq.core.config import Settings
from integrateiq.modules.assistant import documents
from integrateiq.modules.assistant.models import Chunk, Document


@asynccontextmanager
async def client(settings: Settings) -> AsyncIterator[AsyncOpenAI]:
    if not settings.azure_openai_endpoint or (
        settings.ai_backend != "azure" and settings.retrieval_backend != "azure"
    ):
        raise ValueError("Azure AI disabled")
    async with ManagedIdentityCredential(
        client_id=str(settings.azure.client_id) if settings.azure else None
    ) as credential:
        provider = get_bearer_token_provider(
            credential, "https://ai.azure.com/.default"
        )
        async with AsyncOpenAI(
            base_url=settings.azure_openai_endpoint.rstrip("/") + "/openai/v1/",
            api_key=provider,
            max_retries=0,
            timeout=10,
        ) as sdk:
            yield sdk


@dataclass(frozen=True)
class AzureChat:
    settings: Settings

    async def complete[T: BaseModel](
        self, prompt: str, content: str, schema: type[T], *, limit: int
    ) -> tuple[T, int]:
        assert self.settings.azure_openai_chat_deployment
        async with client(self.settings) as sdk:
            result = await sdk.chat.completions.parse(
                model=self.settings.azure_openai_chat_deployment,
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": content},
                ],
                response_format=schema,
                max_completion_tokens=limit,
            )
        [choice] = result.choices
        parsed = choice.message.parsed
        if (
            choice.finish_reason != "stop"
            or not isinstance(parsed, schema)
            or not result.usage
            or type(result.usage.total_tokens) is not int
            or not 0 <= result.usage.total_tokens <= 2**31 - 1
        ):
            raise ValueError("Missing structured answer or invalid usage")
        return parsed, result.usage.total_tokens


@asynccontextmanager
async def index(settings: Settings) -> AsyncIterator[SearchClient]:
    assert settings.azure_search_endpoint and settings.azure_search_index
    async with (
        ManagedIdentityCredential(
            client_id=str(settings.azure.client_id) if settings.azure else None
        ) as credential,
        SearchClient(
            settings.azure_search_endpoint,
            settings.azure_search_index,
            credential,
            retry_total=0,
        ) as search,
    ):
        yield search


async def vectors(
    settings: Settings, values: list[str]
) -> tuple[list[list[float]], int]:
    assert settings.azure_openai_embedding_deployment
    async with client(settings) as sdk:
        response = await sdk.embeddings.create(
            input=values, model=settings.azure_openai_embedding_deployment
        )
    data = sorted(response.data, key=lambda item: item.index)
    if [item.index for item in data] != list(range(len(values))):
        raise ValueError("Incomplete embeddings")
    return [item.embedding for item in data], response.usage.total_tokens


async def retrieve(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    tenant: UUID,
    query: str,
) -> tuple[list[documents.Passage], int]:
    embeddings, tokens = await vectors(settings, [query])
    keys: list[tuple[UUID, int, int]] = []
    async with index(settings) as search:
        hits = await search.search(
            search_text=query,
            filter=f"tenant eq '{tenant}'",
            vector_queries=[
                VectorizedQuery(
                    vector=embeddings[0], fields="vector", k_nearest_neighbors=8
                )
            ],
            select=["key"],
            top=4,
        )
        async for hit in hits:
            org, doc, version, number = hit["key"].split("_")
            if org != tenant.hex or len(keys) >= 4:
                raise ValueError("Unexpected search result")
            keys.append((UUID(doc), int(version), int(number)))
    if not keys:
        return [], tokens
    async with sessions() as db:
        rows = await db.execute(
            documents.active(tenant).where(
                tuple_(Chunk.document_id, Chunk.version, Chunk.number).in_(keys)
            )
        )
        approved = {
            (row.document_id, row.version, row.number): documents.passage(row, title)
            for row, title in rows
        }
    return [approved[k] for k in keys if k in approved], tokens


async def synchronize(
    settings: Settings, sessions: async_sessionmaker[AsyncSession]
) -> bool:
    """Publish one version or purge one tombstone. Stable keys allow retries."""
    if settings.retrieval_backend != "azure":
        return False
    async with sessions() as db:
        doc = await db.scalar(
            select(Document)
            .filter_by(indexed=False)
            .order_by(Document.retired_at.is_(None), Document.approved_at)
            .limit(1)
        )
        if not doc:
            return False
        tenant, key, version = doc.organization_id, doc.id, doc.version
        retired = doc.retired_at is not None
        ids = [
            {"key": f"{tenant.hex}_{key.hex}_{version}_{n}"}
            for n in range(1, doc.parts + 1)
        ]
        texts = list(
            await db.scalars(
                select(Chunk.content)
                .filter_by(organization_id=tenant, document_id=key, version=version)
                .order_by(Chunk.number)
            )
        )
    async with index(settings) as search:
        if retired:
            results = await search.delete_documents(documents=ids)
        else:
            if len(texts) != len(ids):
                return False
            embeddings, _ = await vectors(settings, texts)
            results = await search.upload_documents(
                documents=[
                    {**item, "tenant": str(tenant), "content": text, "vector": vector}
                    for item, text, vector in zip(ids, texts, embeddings, strict=True)
                ]
            )
        if len(results) != len(ids) or not all(item.succeeded for item in results):
            raise ValueError("Incomplete search update")
    async with sessions.begin() as db:
        current = await db.get(Document, (tenant, key, version), with_for_update=True)
        if current:
            current.indexed = (current.retired_at is not None) == retired
    return True
