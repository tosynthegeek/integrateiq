"""Tenant-isolated local SFTP-only partner. Provision demo keys on first boot."""

import asyncio
import os
import re
from collections.abc import Awaitable
from pathlib import Path

from integrateiq.connectors.sftp import asyncssh
from integrateiq.modules.identity.seed import demo_id

NORTH = str(demo_id("north"))
SOUTH = str(demo_id("south"))
STORAGE = Path("/app/.local/storage")
KEYS = Path("/app/.local/sftp-keys")
ROOTS = {NORTH: STORAGE / "shipments", SOUTH: STORAGE / "shipments-south"}


def load_or_create(path: Path) -> asyncssh.SSHKey:
    if not path.exists():
        asyncssh.generate_private_key("ssh-ed25519").write_private_key(path)
    return asyncssh.read_private_key(path)


class Partner(asyncssh.SSHServer):
    def __init__(self, clients: dict[str, asyncssh.SSHKey]):
        self.clients = clients

    def public_key_auth_supported(self) -> bool:
        return True

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        return username in self.clients and key == self.clients[username]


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
        if match and self.channel.get_extra_info("username") == NORTH:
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
    server = load_or_create(STORAGE / "host.key")
    clients = {}
    for name, root in ROOTS.items():
        root.mkdir(exist_ok=True)
        directory = KEYS / name
        directory.mkdir(exist_ok=True)
        pin = directory / "host.pub"
        if not pin.exists():
            server.write_public_key(pin)
        if asyncssh.read_public_key(pin) != server.convert_to_public():
            raise RuntimeError("Local SFTP host key and configured pin differ")
        clients[name] = load_or_create(directory / "logistics.key").convert_to_public()
    async with await asyncssh.listen(
        "0.0.0.0",
        8022,
        server_factory=lambda: Partner(clients),
        server_host_keys=[server],
        sftp_factory=lambda channel: Files(
            channel, chroot=bytes(ROOTS[channel.get_extra_info("username")])
        ),
        config=None,
    ) as listener:
        await listener.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
