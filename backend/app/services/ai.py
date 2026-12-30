"""AI orchestration: provider choice, budgets, validation, bounded retries, labelled fallback.

Tasks receive JSON and return JSON. They have no tools, no database handle and no way to act.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal

from pydantic import ValidationError

from ..core.config import get_settings, resolve_secret
from ..core.errors import AppError, BudgetExceeded, ProviderError, ProviderInvalidOutput, ProviderNotConfigured
from ..db.base import SessionLocal
from ..models import Organization, ProviderConfig, ProviderUsage
from ..prompts import PROMPTS
from ..providers.llm.base import LLMProvider, TaskRequest, TaskResult
from ..providers.llm.rules import RuleProvider
from ..providers.llm.tasks import TASKS
from .budgets import spending

MAX_INPUT_CHARS = 60_000
_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_factory_override = None  # tests inject a provider here


def set_provider_override(factory) -> None:
    global _factory_override
    _factory_override = factory


def build_llm(config: ProviderConfig | None, org: Organization) -> LLMProvider | None:
    """None means: use the built-in rules. An external provider is only used when an administrator enabled it
    AND allowed external processing for the organization."""
    if get_settings().is_demo or config is None or not config.enabled or config.adapter == "rules":
        return None
    if not (org.settings or {}).get("external_ai_allowed"):
        return None
    return make_llm(config)


def make_llm(config: ProviderConfig) -> LLMProvider:
    from ..providers.llm.remote import AnthropicProvider, OpenAIProvider

    if config.adapter == "rules":
        return RuleProvider()
    key = resolve_secret(config.secret_ref)
    if not key:
        raise ProviderNotConfigured(f"The secret {config.secret_ref or '(none)'} is not set on the server")
    cls = {"anthropic": AnthropicProvider, "openai": OpenAIProvider}.get(config.adapter)
    if cls is None:
        raise ProviderNotConfigured(f"Unknown AI adapter '{config.adapter}'")
    return cls(key, config.config.get("model", ""))


def _evidence_ids(data) -> set[str]:
    out: set[str] = set()
    if isinstance(data, dict):
        for key, value in data.items():
            if key in ("evidence_ids", "citations", "claim_ids"):
                out |= {str(x) for x in value}
            else:
                out |= _evidence_ids(value)
    elif isinstance(data, list):
        for value in data:
            out |= _evidence_ids(value)
    return out


def validate(task: str, data: dict, allowed_ids: set[str] | None) -> dict:
    try:
        clean = TASKS[task].model_validate(data).model_dump()
    except ValidationError as exc:
        where = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors()[:3])
        raise ProviderInvalidOutput(f"The AI result did not match the expected structure ({where})") from exc
    if allowed_ids is not None:
        unknown = _evidence_ids(clean) - allowed_ids
        if unknown:
            raise ProviderInvalidOutput("The AI result cited sources that were not provided")
    return clean


def _cost(org: Organization, provider: str, model: str, tin: int | None, tout: int | None):
    """Estimate from the operator's price table (per million tokens). Unknown prices give None, not zero."""
    if provider == "rules":
        return Decimal(0), None
    price = (org.settings or {}).get("ai_prices", {}).get(model)
    if not price or tin is None or tout is None:
        return None, None
    amount = (Decimal(str(price["input"])) * tin + Decimal(str(price["output"])) * tout) / 1_000_000
    return amount, price.get("currency", "USD")


def _record(org_id, result: TaskResult | None, *, task, run_id, status, provider, model, version) -> None:
    with SessionLocal() as db:
        org = db.get(Organization, org_id)
        cost, currency = _cost(org, provider, model, result.input_tokens if result else None, result.output_tokens if result else None)
        db.add(ProviderUsage(organization_id=org_id, kind="llm", adapter=provider, model=model, task=task, run_id=run_id,
                             status=status, input_tokens=result.input_tokens if result else None,
                             output_tokens=result.output_tokens if result else None, cost_estimate=cost,
                             cost_currency=currency, latency_ms=result.latency_ms if result else None, prompt_version=version))
        db.commit()


def run_task(org_id, task: str, data: dict, *, allowed_ids: set[str] | None = None, run_id=None, locale: str = "en",
             max_output_tokens: int = 2000, fallback: bool = True) -> TaskResult:
    version, instructions = PROMPTS[task]
    size = len(json.dumps(data, ensure_ascii=False, default=str))
    if size > MAX_INPUT_CHARS:
        raise AppError("The input for this AI task is too large", "input_too_large")
    with SessionLocal() as db:
        org = db.get(Organization, org_id)
        config = db.query(ProviderConfig).filter_by(organization_id=org_id, kind="llm").one_or_none()
        reason = None
        try:
            provider = _factory_override() if _factory_override else build_llm(config, org)
        except ProviderNotConfigured as exc:
            provider, reason = None, exc.message
    request = TaskRequest(task, version, instructions, data, TASKS[task], locale, max_output_tokens)
    if provider is not None:
        # Contact details are not needed by any task, so they never leave the machine.
        request.input = json.loads(_ADDRESS.sub("[address removed]", json.dumps(data, ensure_ascii=False, default=str)))
        for _attempt in range(2):
            result = None
            try:
                with spending(org_id, {"ai_requests": 1, "ai_tokens": size // 3 + max_output_tokens}, run_id=run_id) as actual:
                    result = provider.run(request)
                    if result.input_tokens is not None and result.output_tokens is not None:
                        actual["ai_tokens"] = result.input_tokens + result.output_tokens
                if result.status == "ok":
                    result.data = validate(task, result.data, allowed_ids)
                    _record(org_id, result, task=task, run_id=run_id, status="ok", provider=provider.name, model=result.model, version=version)
                    return result
                reason = {"refused": "The AI provider declined this request", "truncated": "The AI answer was cut off",
                          "invalid": "The AI answer was not valid"}[result.status]
                _record(org_id, result, task=task, run_id=run_id, status=result.status, provider=provider.name, model=result.model, version=version)
                if result.status == "refused":
                    break
                request.max_output_tokens = min(request.max_output_tokens * 2, 8000)
            except BudgetExceeded as exc:
                reason = exc.message
                break
            except ProviderInvalidOutput as exc:
                reason = exc.message
                _record(org_id, result, task=task, run_id=run_id, status="invalid", provider=provider.name,
                        model=getattr(provider, "model", ""), version=version)
            except ProviderError as exc:
                reason = exc.message
                _record(org_id, None, task=task, run_id=run_id, status=exc.code, provider=provider.name,
                        model=getattr(provider, "model", ""), version=version)
                if not exc.retryable:
                    break
        if not fallback:
            raise ProviderError(reason or "The AI provider failed")
    rules = RuleProvider()
    request.input = data
    result = rules.run(request)
    result.data = validate(task, result.data, allowed_ids)
    if reason:
        result.notes.append(f"Built-in rules were used: {reason}")
    _record(org_id, result, task=task, run_id=run_id, status="fallback" if reason else "ok", provider="rules",
            model=rules.model, version=version)
    return result


def revision(result: TaskResult) -> str:
    return f"{result.provider}:{result.model}"
