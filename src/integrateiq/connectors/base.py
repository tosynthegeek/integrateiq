"""Shared connector policy and health results."""

from typing import Literal

from pydantic import BaseModel


class TargetDenied(Exception):
    pass


class ProbeResult(BaseModel):
    healthy: bool
    reason: Literal["ok", "timeout", "unreachable", "redirect", "upstream_error"]
