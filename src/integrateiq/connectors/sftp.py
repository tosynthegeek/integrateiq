"""Pinned SFTP v3 transport for a single, tenant-specific shipment directory."""

import asyncio
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from cryptography.utils import CryptographyDeprecationWarning
from pydantic import BaseModel, ConfigDict, Field

from integrateiq.connectors import batch
from integrateiq.connectors.base import ProbeResult, TargetDenied
from integrateiq.connectors.shipments import (
    FILENAME,
    MAX_BYTES,
    MAX_FILES,
    Filter,
    InvalidShipment,
    Key,
    Listing,
    Shipment,
    decode,
)
from integrateiq.core.config import Settings

# AsyncSSH 2.24 imports deprecated DSA type aliases. Only Ed25519 is enabled here.
with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message="DSA is deprecated.*",
        category=CryptographyDeprecationWarning,
        module=r"asyncssh\..*",
    )
    import asyncssh
    from asyncssh.constants import FILEXFER_TYPE_REGULAR

UPLOAD = "shipment.upload"
DESTINATION = uuid5(NAMESPACE_URL, "local:logistics-sftp/shipments")
LOCAL_PORT = 18082


class SftpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    protocol: Literal["sftp"]
    name: str = Field(min_length=1, max_length=120)
    target: Literal["shipments"]
    secret_ref: Literal["logistics"]
    timeout_seconds: int = Field(default=5, ge=1, le=10, strict=True)


class NotPublished(OSError):
    """The final rename has not been attempted."""


class AccessDenied(Exception):
    """The authenticated server refused file access before publication."""


class Conflict(Exception):
    """A different file already occupies the requested destination."""


def validate_target(config: SftpConfig, tenant: UUID, settings: Settings) -> Path:
    if (
        settings.app_env not in {"development", "test"}
        or settings.sftp_host not in {"127.0.0.1", "logistics-sftp"}
        or settings.local_sftp_keys is None
    ):
        raise TargetDenied
    directory = settings.local_sftp_keys / str(tenant)
    if (
        not (directory / "host.pub").is_file()
        or not (directory / f"{config.secret_ref}.key").is_file()
    ):
        raise TargetDenied
    return directory


class _Malformed(InvalidShipment):
    pass


async def _read_bytes(
    client: asyncssh.SFTPClient, path: str, *, mtime: int | None = None
) -> bytes | None:
    try:
        attrs = await client.lstat(path)
    except asyncssh.SFTPNoSuchFile:
        return None
    if (
        attrs.type != FILEXFER_TYPE_REGULAR
        or attrs.size is None
        or not 0 < attrs.size <= MAX_BYTES
    ):
        raise InvalidShipment("Unsafe file type or size")
    if mtime is not None and attrs.mtime != mtime:
        raise OSError("Shipment changed during listing")
    async with client.open(path, "rb", encoding=None, max_requests=1) as remote:
        data = await remote.read(MAX_BYTES + 1)
    if len(data) != attrs.size:
        raise InvalidShipment("File changed during transfer")
    return data


async def _read(
    client: asyncssh.SFTPClient, path: str, key: Key, *, mtime: int | None = None
) -> Shipment | None:
    data = await _read_bytes(client, path, mtime=mtime)
    if data is None:
        return None
    try:
        return decode(data, key)
    except InvalidShipment:
        raise _Malformed("Invalid shipment CSV") from None


@dataclass(frozen=True)
class Logistics:
    config: SftpConfig
    tenant: UUID
    settings: Settings

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[asyncssh.SFTPClient]:
        directory = validate_target(self.config, self.tenant, self.settings)
        host = self.settings.sftp_host
        try:
            host_key = asyncssh.read_public_key(directory / "host.pub")
            key = asyncssh.read_private_key(directory / "logistics.key")
            if (
                host_key.get_algorithm() != "ssh-ed25519"
                or key.get_algorithm() != "ssh-ed25519"
            ):
                raise TargetDenied
            async with (
                asyncio.timeout(self.config.timeout_seconds),
                asyncssh.connect(
                    host,
                    port=LOCAL_PORT if host == "127.0.0.1" else 8022,
                    username=str(self.tenant),
                    known_hosts=([host_key], [], []),
                    client_keys=[key],
                    server_host_key_algs=["ssh-ed25519"],
                    config=None,
                    agent_path=None,
                    preferred_auth="publickey",
                ) as ssh,
                ssh.start_sftp_client(sftp_version=3) as client,
            ):
                yield client
        except (
            asyncssh.HostKeyNotVerifiable,
            asyncssh.PermissionDenied,
            asyncssh.KeyImportError,
        ):
            raise TargetDenied from None
        except asyncssh.SFTPPermissionDenied:
            raise AccessDenied from None
        except asyncssh.Error, OSError:
            raise OSError("SFTP transfer unavailable") from None

    async def health_check(self) -> ProbeResult:
        try:
            async with self._session() as client:
                if not await client.isdir("/"):
                    raise TargetDenied
        except AccessDenied:
            raise TargetDenied from None
        except OSError:
            return ProbeResult(healthy=False, reason="unreachable")
        return ProbeResult(healthy=True, reason="ok")

    async def _entries(
        self, client: asyncssh.SFTPClient, prefix: str
    ) -> list[tuple[str, asyncssh.SFTPAttrs]]:
        files = []
        inspected = 0
        async for item in client.scandir("/"):
            inspected += 1
            if inspected > 512:
                raise InvalidShipment("Directory scan limit exceeded")
            name = item.filename
            if not isinstance(name, str):
                raise InvalidShipment("Invalid remote filename")
            match = FILENAME.fullmatch(name)
            if not match or not match[1].startswith(prefix):
                continue
            if len(files) >= MAX_FILES or item.attrs.type != FILEXFER_TYPE_REGULAR:
                raise InvalidShipment("Invalid shipment listing")
            files.append((match[1], item.attrs))
        return files

    async def list_files(self, query: Filter) -> Listing:
        async with self._session() as client:
            entries = await self._entries(client, query.prefix)
        return Listing(files=[Key(order_id=key).filename for key, _ in entries])

    async def page(
        self, partition: batch.Partition, window: batch.Window
    ) -> batch.Page:
        async with self._session() as client:
            positions: list[batch.Position] = []
            for key, attrs in await self._entries(client, partition.partition):
                if attrs.mtime is None:
                    raise InvalidShipment("Missing modification time")
                position = (attrs.mtime, key)
                if position > window.after and (
                    window.snapshot is None or attrs.mtime <= window.snapshot
                ):
                    positions.append(position)
            positions.sort()
            snapshot = (
                window.snapshot
                if window.snapshot is not None
                else (positions[-1][0] if positions else 0)
            )
            rows = []
            for stamp, order in positions[: window.limit]:
                key_model = Key(order_id=order)
                try:
                    value = await _read(
                        client, "/" + key_model.filename, key_model, mtime=stamp
                    )
                    if value is None:
                        raise OSError("Shipment disappeared during transfer")
                except _Malformed:
                    value = None
                rows.append(batch.Row((stamp, order), value))
        page = batch.Page(rows, snapshot, len(positions) > window.limit)
        page.validate(window)
        return page

    async def download(self, key: Key) -> Shipment | None:
        async with self._session() as client:
            return await _read(client, "/" + key.filename, key)

    async def observe(self, keys: list[Key]) -> dict[str, str | None]:
        """Missing files map to None. Unreadable files have no observation."""
        if len(keys) > 50:
            raise InvalidShipment("Too many files")
        observed = {}
        if keys:
            async with self._session() as client:
                for key in keys:
                    try:
                        data = await _read_bytes(client, "/" + key.filename)
                    except InvalidShipment, asyncssh.SFTPPermissionDenied:
                        continue
                    observed[key.order_id] = (
                        sha256(data).hexdigest() if data is not None else None
                    )
        return observed

    async def upload(self, row: Shipment) -> Shipment:
        final = "/" + row.filename
        temporary = f"/.{uuid4().hex}.part"
        publishing = False
        try:
            async with self._session() as client:
                existing = await _read(client, final, row)
                if existing is not None:
                    if existing.digest != row.digest:
                        raise Conflict
                    return existing
                created = False
                try:
                    async with client.open(temporary, "xb", encoding=None) as remote:
                        created = True
                        await remote.write(row.encode())
                    staged = await _read(client, temporary, row)
                    if staged is None or staged.digest != row.digest:
                        raise InvalidShipment("Temporary file mismatch")
                    # Standard v3 rename refuses an existing destination.
                    publishing = True
                    await client.rename(temporary, final)
                    created = False
                    delivered = await _read(client, final, row)
                    if delivered is None or delivered.digest != row.digest:
                        raise OSError("Unconfirmed shipment")
                    return delivered
                finally:
                    if created:
                        with suppress(asyncssh.Error, OSError):
                            await asyncio.wait_for(client.remove(temporary), 1)
        except InvalidShipment, AccessDenied:
            if publishing:
                raise OSError("Unconfirmed shipment") from None
            raise
        except OSError:
            if not publishing:
                raise NotPublished from None
            raise
