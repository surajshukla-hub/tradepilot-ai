"""Official Anthropic and OpenAI SDK adapters with schema-constrained output.

The model id always comes from configuration. Whatever the API guarantees about the format, the caller
validates the result again (services/ai.py).
"""
from __future__ import annotations

import json
import time
from typing import Any

from ...core.errors import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderInvalidOutput,
    ProviderNotConfigured,
    ProviderQuota,
    ProviderTransient,
)
from .base import UNTRUSTED_PREAMBLE, TaskRequest, TaskResult


def strict_schema(model) -> dict:
    """JSON schema with every property required and no extras, which both APIs' strict modes expect."""
    schema = model.model_json_schema()

    def walk(node: Any):
        if isinstance(node, dict):
            for key in ("minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "default", "title",
                        "pattern", "exclusiveMinimum", "exclusiveMaximum"):
                if not isinstance(node.get(key), dict):
                    node.pop(key, None)
            if isinstance(node.get("properties"), dict):
                node["additionalProperties"] = False
                node["required"] = list(node["properties"])
                for child in node["properties"].values():
                    walk(child)
            for key, value in node.items():
                if key != "properties":
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(schema)
    return schema


def _parse(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ProviderInvalidOutput("The AI provider returned text that is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ProviderInvalidOutput("The AI provider returned an unexpected structure")
    return data


def _map_error(exc: Exception, sdk) -> Exception:
    if isinstance(exc, sdk.APITimeoutError):
        return ProviderTransient("The AI provider timed out", "provider_timeout")
    if isinstance(exc, sdk.APIConnectionError):
        return ProviderTransient("The AI provider could not be reached")
    if isinstance(exc, (sdk.AuthenticationError, sdk.PermissionDeniedError)):
        return ProviderAuthError("The AI provider rejected the API key")
    if isinstance(exc, sdk.RateLimitError):
        return ProviderQuota("The AI provider's rate limit or quota is reached")
    if isinstance(exc, sdk.NotFoundError):
        return ProviderBadRequest("The configured AI model was not found")
    if isinstance(exc, sdk.APIStatusError):
        if exc.status_code >= 500:
            return ProviderTransient(f"The AI provider returned an error ({exc.status_code})")
        return ProviderBadRequest(f"The AI provider rejected the request ({exc.status_code})")
    return ProviderTransient("The AI provider call failed")


class _Remote:
    name = ""
    external = True

    def run(self, request: TaskRequest) -> TaskResult:
        raise NotImplementedError

    def __init__(self, api_key: str, model: str, http_client=None):
        if not model:
            raise ProviderNotConfigured("Set the AI model name in Settings > Integrations")
        self.model = model
        self._key, self._http = api_key, http_client

    def test(self) -> str:
        from pydantic import BaseModel

        class Ping(BaseModel):
            ok: bool
        self.run(TaskRequest("ping", "1", "Return ok=true.", {}, Ping, max_output_tokens=200, timeout=20))
        return f"Connected to {self.model}"


class AnthropicProvider(_Remote):
    name = "anthropic"

    def run(self, request: TaskRequest) -> TaskResult:
        import anthropic

        kwargs: dict[str, Any] = {"http_client": self._http} if self._http else {}
        client = anthropic.Anthropic(api_key=self._key, max_retries=0, timeout=request.timeout, **kwargs)
        started = time.monotonic()
        try:
            r = client.messages.create(
                model=self.model, max_tokens=request.max_output_tokens,
                system=f"{request.instructions}\n\n{UNTRUSTED_PREAMBLE}",
                messages=[{"role": "user", "content": json.dumps(request.input, ensure_ascii=False)}],
                output_config={"format": {"type": "json_schema", "schema": strict_schema(request.output)}})
        except anthropic.AnthropicError as exc:
            raise _map_error(exc, anthropic) from exc
        usage: dict[str, Any] = dict(input_tokens=r.usage.input_tokens, output_tokens=r.usage.output_tokens,
                     latency_ms=int((time.monotonic() - started) * 1000))
        if r.stop_reason == "refusal":
            return TaskResult({}, self.name, r.model, status="refused", **usage)
        if r.stop_reason in ("max_tokens", "model_context_window_exceeded"):
            return TaskResult({}, self.name, r.model, status="truncated", **usage)
        text = "".join(b.text for b in r.content if b.type == "text")
        try:
            return TaskResult(_parse(text), self.name, r.model, **usage)
        except ProviderInvalidOutput:
            return TaskResult({}, self.name, r.model, status="invalid", **usage)


class OpenAIProvider(_Remote):
    name = "openai"

    def run(self, request: TaskRequest) -> TaskResult:
        import openai

        kwargs: dict[str, Any] = {"http_client": self._http} if self._http else {}
        client = openai.OpenAI(api_key=self._key, max_retries=0, timeout=request.timeout, **kwargs)
        started = time.monotonic()
        try:
            r = client.responses.create(
                model=self.model, max_output_tokens=request.max_output_tokens, store=False,
                instructions=f"{request.instructions}\n\n{UNTRUSTED_PREAMBLE}",
                input=json.dumps(request.input, ensure_ascii=False),
                text={"format": {"type": "json_schema", "name": request.task, "strict": True,
                                 "schema": strict_schema(request.output)}})
        except openai.OpenAIError as exc:
            raise _map_error(exc, openai) from exc
        usage: dict[str, Any] = dict(input_tokens=r.usage.input_tokens if r.usage else None,
                     output_tokens=r.usage.output_tokens if r.usage else None,
                     latency_ms=int((time.monotonic() - started) * 1000))
        parts = [c for item in r.output if item.type == "message" for c in item.content]
        if any(c.type == "refusal" for c in parts):
            return TaskResult({}, self.name, r.model, status="refused", **usage)
        if r.status != "completed":
            return TaskResult({}, self.name, r.model, status="truncated", **usage)
        try:
            return TaskResult(_parse("".join(c.text for c in parts if c.type == "output_text")), self.name, r.model, **usage)
        except ProviderInvalidOutput:
            return TaskResult({}, self.name, r.model, status="invalid", **usage)
