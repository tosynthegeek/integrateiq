"""Structured inference only. Adapters receive no database session or action tools."""

from dataclasses import dataclass
from typing import Protocol

import httpx
from pydantic import BaseModel

from integrateiq.core.config import ChatTarget, Settings


class Chat(Protocol):
    async def complete[T: BaseModel](
        self, prompt: str, content: str, schema: type[T], *, limit: int
    ) -> tuple[T, int]: ...


@dataclass(frozen=True)
class ChatCompletions:
    """Use only the selected profile's credentials, including on developer machines."""

    target: ChatTarget

    async def complete[T: BaseModel](
        self, prompt: str, content: str, schema: type[T], *, limit: int
    ) -> tuple[T, int]:
        headers = {}
        if self.target.key:
            headers["Authorization"] = f"Bearer {self.target.key.get_secret_value()}"
        body = {
            "model": self.target.model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": content},
            ],
            "max_completion_tokens": limit,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "schema": schema.model_json_schema(),
                    "strict": True,
                },
            },
        }
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=10
        ) as client:
            response = await client.post(
                self.target.endpoint + "chat/completions", headers=headers, json=body
            )
            response.raise_for_status()
        result = response.json()
        [choice] = result["choices"]
        message = choice["message"]
        tokens = result["usage"]["total_tokens"]
        if (
            choice["finish_reason"] != "stop"
            or message["role"] != "assistant"
            or message.get("refusal")
            or message.get("tool_calls")
            or type(tokens) is not int
            or not 0 <= tokens <= 2**31 - 1
        ):
            raise ValueError("Missing structured answer or invalid usage")
        return schema.model_validate_json(message["content"], strict=True), tokens


def resolve(settings: Settings) -> Chat:
    target = settings.chat_target
    if not target:
        raise ValueError("No inference provider configured")
    if settings.ai_backend == "azure":
        from integrateiq.modules.assistant.azure import AzureChat

        return AzureChat(settings)
    return ChatCompletions(target)
