"""Bounded JSON decoding and the local webhook signing protocol."""

import hmac
import json
import re
import time
from typing import Any, Never
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

MAX_BODY_BYTES = 1024 * 1024
INLINE_LIMIT = 64 * 1024
KEY_PATTERN = r"^[A-Za-z0-9_.:-]{1,128}$"


class WebhookEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    id: str = Field(pattern=KEY_PATTERN)
    type: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")
    data: dict[str, Any]


def valid_signature(
    endpoint_id: UUID, secret: SecretStr, timestamp: str, signature: str, raw: bytes
) -> bool:
    if (
        not re.fullmatch(r"[0-9]{10}", timestamp)
        or abs(time.time() - int(timestamp)) > 300
    ):
        return False
    signed = f"{endpoint_id}.{timestamp}.".encode() + raw
    expected = hmac.digest(secret.get_secret_value().encode(), signed, "sha256")
    return hmac.compare_digest(signature.encode(), b"sha256=" + expected.hex().encode())


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _reject_number(_: str) -> Never:
    raise ValueError("Use integers or decimal strings")


def _check_depth(value: Any, depth: int = 0) -> None:
    if isinstance(value, dict | list):
        if depth >= 32:
            raise ValueError("Too many nested containers")
        for child in value.values() if isinstance(value, dict) else value:
            _check_depth(child, depth + 1)


def decode(raw: bytes) -> dict[str, Any]:
    value = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_number,
        parse_float=_reject_number,
    )
    if not isinstance(value, dict):
        raise ValueError("Expected an object")
    _check_depth(value)
    return value


def encode(event: dict[str, Any]) -> bytes:
    return json.dumps(
        event,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()
