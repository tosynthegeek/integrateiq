"""Immutable local input objects for development and tests."""

import os
from hashlib import sha256
from pathlib import Path
from uuid import UUID


def read_input(
    root: Path, tenant: UUID, object_id: UUID, size: int, digest: bytes
) -> bytes:
    with (root / tenant.hex / object_id.hex).open("rb") as source:
        content = source.read(size + 1)
    if len(content) != size or sha256(content).digest() != digest:
        raise OSError("Input integrity check failed")
    return content


def save_input(
    root: Path, tenant: UUID, object_id: UUID, content: bytes, digest: bytes
) -> None:
    folder = root / tenant.hex
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / object_id.hex
    with path.open("xb") as target:
        target.write(content)
        target.flush()
        os.fsync(target.fileno())
    for directory in (folder, root):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    read_input(root, tenant, object_id, len(content), digest)
