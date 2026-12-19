"""Load and verify a pinned trigger input for execution or recovery."""

import asyncio
from hashlib import sha256
from typing import Any

from integrateiq.core.config import Settings
from integrateiq.infrastructure import managed
from integrateiq.infrastructure.payloads import read_input
from integrateiq.modules.executions.models import TriggerEvent
from integrateiq.modules.triggers.inputs import decode


async def load_event(receipt: TriggerEvent, settings: Settings) -> dict[str, Any]:
    data = receipt.input_bytes
    if data is None:
        if receipt.object_id is None:
            raise ValueError("Missing input")
        if settings.azure:
            data = await managed.input_object(
                settings.azure,
                receipt.organization_id,
                receipt.object_id,
                receipt.input_size,
                receipt.input_hash,
            )
        else:
            data = await asyncio.to_thread(
                read_input,
                settings.local_storage_path,
                receipt.organization_id,
                receipt.object_id,
                receipt.input_size,
                receipt.input_hash,
            )
    elif len(data) != receipt.input_size or sha256(data).digest() != receipt.input_hash:
        raise ValueError("Corrupt input")
    return decode(data)
