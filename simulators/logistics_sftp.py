"""North Store's local SFTP-only partner. Provision demo keys on first boot."""

import asyncio
import os
import re
from collections.abc import Awaitable
from pathlib import Path

from integrateiq.connectors.sftp import asyncssh
from integrateiq.modules.identity.seed import demo_id

NORTH = str(demo_id("north"))
STORAGE = Path("/app/.local/storage")
KEYS = Path("/app/.local/sftp-keys") / NORTH
ROOT = STORAGE / "shipments"


def load_or_create(path: Path) -> asyncssh.SSHKey:
    if not path.exists():
        asyncssh.generate_private_key("ssh-ed25519").write_private_key(path)
    return asyncssh.read_private_key(path)


class Partner(asyncssh.SSHServer):
    def __init__(self, client: asyncssh.SSHKey):
        self.client = client

    def public_key_auth_supported(self) -> bool:
        return True

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        return username == NORTH and key == self.client


class Files(asyncssh.SFTPServer):
    def lstat(
        self, path: bytes
    ) -> (
        os.stat_result
        | asyncssh.SFTPAttrs
        | Awaitable[os.stat_result | asyncssh.SFTPAttrs]
    ):
        # The demo reserves this prefix for a single denied preflight per order.
        # Keep markers outside the SFTP root so a reconnect cannot reset a fault.
        match = re.fullmatch(rb"/shipment-HOLD-([0-9a-f]{32})\.csv", path)
        if match:
            try:
                (STORAGE / ("held-" + match[1].decode("ascii"))).touch(exist_ok=False)
            except FileExistsError:
                pass
            else:
                raise asyncssh.SFTPPermissionDenied("Shipment directory on hold")
        return super().lstat(path)

    def symlink(self, oldpath: bytes, newpath: bytes) -> None:
        raise asyncssh.SFTPPermissionDenied("No symlinks")

    def link(self, oldpath: bytes, newpath: bytes) -> None:
        raise asyncssh.SFTPPermissionDenied("No links")

    def posix_rename(self, oldpath: bytes, newpath: bytes) -> None:
        raise asyncssh.SFTPPermissionDenied("No overwrite")


async def main() -> None:
    os.umask(0o077)
    KEYS.mkdir(exist_ok=True)
    ROOT.mkdir(exist_ok=True)
    server = load_or_create(STORAGE / "host.key")
    pin = KEYS / "host.pub"
    if not pin.exists():
        server.write_public_key(pin)
    if asyncssh.read_public_key(pin) != server.convert_to_public():
        raise RuntimeError("Local SFTP host key and configured pin differ")
    client = load_or_create(KEYS / "logistics.key").convert_to_public()
    async with await asyncssh.listen(
        "0.0.0.0",
        8022,
        server_factory=lambda: Partner(client),
        server_host_keys=[server],
        sftp_factory=lambda channel: Files(channel, chroot=bytes(ROOT)),
        config=None,
    ) as listener:
        await listener.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
