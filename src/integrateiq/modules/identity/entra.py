"""Single-directory delegated access tokens. Never discover keys from token URLs."""

import asyncio
from time import monotonic
from typing import Any
from uuid import UUID

import httpx
import jwt

from integrateiq.core.config import EntraConfig


class KeysUnavailable(Exception):
    pass


class Verifier:
    def __init__(self, config: EntraConfig) -> None:
        self.config = config
        self.keys: dict[str, jwt.PyJWK] = {}
        self.lock = asyncio.Lock()
        self.expires = self.refresh_after = 0.0

    async def _load(self) -> dict[str, jwt.PyJWK]:
        url = f"https://login.microsoftonline.com/{self.config.tenant_id}/discovery/v2.0/keys"
        async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
            response = await client.get(url)
            response.raise_for_status()
            return {
                item["kid"]: jwt.PyJWK.from_dict(item, algorithm="RS256")
                for item in response.json()["keys"]
                if item.get("use") == "sig" and item.get("kty") == "RSA"
            }

    async def _key(self, kid: str) -> jwt.PyJWK | None:
        async with self.lock:
            now = monotonic()
            if now < self.expires and kid in self.keys:
                return self.keys[kid]
            if now >= self.refresh_after:
                # Coalesce key rotation and rate-limit requests for unknown keys.
                self.refresh_after = now + 30
                try:
                    keys = await self._load()
                except (
                    httpx.HTTPError,
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    jwt.PyJWTError,
                ):
                    raise KeysUnavailable from None
                if not keys:
                    raise KeysUnavailable
                self.keys = keys
                self.expires = now + 3600
            if monotonic() >= self.expires:
                raise KeysUnavailable
            return self.keys.get(kid)

    async def _claims(self, token: str) -> dict[str, Any] | None:
        if len(token) > 16384:
            return None
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
                return None
            key = await self._key(kid)
            if not key:
                return None
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=str(self.config.api_id),
                issuer=self.config.issuer,
                options={
                    "require": ["exp", "iat", "nbf", "sub", "tid", "azp", "ver"],
                    "strict_aud": True,
                },
            )
            if (
                claims["ver"] == "2.0"
                and claims["tid"] == str(self.config.tenant_id)
                and all(type(claims[name]) is int for name in ("exp", "iat", "nbf"))
                and isinstance(claims["sub"], str)
                and 0 < len(claims["sub"]) <= 255
            ):
                return claims
        except jwt.PyJWTError, TypeError, ValueError, OverflowError, RecursionError:
            return None
        return None

    async def subject(self, token: str) -> str | None:
        claims = await self._claims(token)
        if (
            claims
            and claims["azp"] == str(self.config.client_id)
            and isinstance(claims.get("scp"), str)
            and "access_as_user" in claims["scp"].split()
        ):
            return claims["sub"]
        return None

    async def timer(self, token: str, client: UUID, principal: UUID) -> bool:
        claims = await self._claims(token)
        return bool(
            claims
            and "scp" not in claims
            and claims.get("oid") == str(principal)
            and claims["azp"] == str(client)
        )
