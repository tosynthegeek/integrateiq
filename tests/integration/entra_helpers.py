"""Ephemeral signing keys and tokens for the isolated directory tests."""

from time import time
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from sqlalchemy.ext.asyncio import AsyncSession

from integrateiq.core.config import EntraConfig, Settings
from integrateiq.modules.identity.models import Membership, User
from integrateiq.modules.identity.seed import demo_id


class Directory:
    def __init__(self, settings: Settings):
        self.config = EntraConfig(tenant_id=uuid4(), client_id=uuid4(), api_id=uuid4())
        self.settings = settings.model_copy(
            update={
                "auth_backend": "entra",
                "local_auth_tokens": {},
                "entra": self.config,
            }
        )
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwk = RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        self.calls = 0

    async def provision(self, session: AsyncSession) -> None:
        user = User(
            issuer=self.config.issuer,
            subject="external-alex",
            display_name="External Alex",
        )
        session.add(user)
        await session.flush()
        for organization, role in (("north", "admin"), ("south", "viewer")):
            session.add(
                Membership(
                    organization_id=demo_id(organization), user_id=user.id, role=role
                )
            )
        await session.commit()

    async def load(self) -> dict[str, jwt.PyJWK]:
        self.calls += 1
        return {"test": jwt.PyJWK.from_dict(self.jwk, algorithm="RS256")}

    def token(self, **overrides: object) -> str:
        now = int(time())
        claims = {
            "tid": str(self.config.tenant_id),
            "iss": self.config.issuer,
            "aud": str(self.config.api_id),
            "azp": str(self.config.client_id),
            "sub": "external-alex",
            "ver": "2.0",
            "scp": "access_as_user",
            "iat": now,
            "exp": now + 600,
            "nbf": now - 1,
            **overrides,
        }
        if claims["scp"] is None:
            del claims["scp"]
        return jwt.encode(
            claims,
            self.key,
            algorithm="RS256",
            headers={"kid": "test"},
        )
