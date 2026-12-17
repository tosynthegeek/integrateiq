"""Explicit local-only demo setup. Reruns preserve existing names and roles."""

import asyncio
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import Settings
from integrateiq.infrastructure.database import create_engine
from integrateiq.modules.identity.auth import LOCAL_ISSUER
from integrateiq.modules.identity.models import Membership, Organization, User


def demo_id(key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"{LOCAL_ISSUER}:{key}")


async def seed(session: AsyncSession) -> None:
    for key, name in [("north", "North Store"), ("south", "South Store")]:
        await session.execute(
            insert(Organization)
            .values(id=demo_id(key), name=name)
            .on_conflict_do_nothing(index_elements=["id"])
        )
    for subject in ("alex", "sam", "tay"):
        await session.execute(
            insert(User)
            .values(
                id=demo_id(subject),
                issuer=LOCAL_ISSUER,
                subject=subject,
                display_name=subject.title(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
    for org, subject, role in [
        ("north", "alex", "admin"),
        ("north", "sam", "operator"),
        ("south", "alex", "viewer"),
        ("south", "tay", "admin"),
    ]:
        await session.execute(
            insert(Membership)
            .values(
                organization_id=demo_id(org),
                user_id=demo_id(subject),
                role=role,
            )
            .on_conflict_do_nothing()
        )


async def main() -> None:
    settings = Settings()
    url = make_url(settings.database_url.get_secret_value())
    if (
        settings.app_env not in {"development", "test"}
        or url.host
        not in {
            "localhost",
            "127.0.0.1",
            "postgres",
        }
        or url.query
    ):
        raise SystemExit("Demo data requires a local development or test database")
    engine = create_engine(settings)
    try:
        async with AsyncSession(engine) as session, session.begin():
            await seed(session)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
