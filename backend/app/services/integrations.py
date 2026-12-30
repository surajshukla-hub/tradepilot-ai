"""Chooses adapters. Demo mode always gets fixtures; other modes never do."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import get_settings, resolve_secret
from ..core.errors import AppError, ProviderNotConfigured, ValidationFailed
from ..db.base import utcnow
from ..models import Organization, ProviderConfig

ADAPTERS = {"search": {"brave"}, "llm": {"rules", "anthropic", "openai"}}
_search_override = None
_fetch_override = None


def override(search=None, fetch=None) -> None:
    """Test hook."""
    global _search_override, _fetch_override
    _search_override, _fetch_override = search, fetch


def get_config(db: Session, org_id, kind: str) -> ProviderConfig | None:
    return db.scalar(select(ProviderConfig).where(ProviderConfig.organization_id == org_id, ProviderConfig.kind == kind))


def search_provider(db: Session, org_id):
    if _search_override:
        return _search_override()
    if get_settings().is_demo:
        from ..fixtures.demo_web import FixtureSearch
        return FixtureSearch()
    config = get_config(db, org_id, "search")
    if config is None or not config.enabled:
        raise ProviderNotConfigured("No search provider is enabled. Add one in Settings > Integrations, or give the project website addresses to start from.")
    return make_search(config)


def make_search(config: ProviderConfig):
    from ..providers.search.brave import BraveSearch

    key = resolve_secret(config.secret_ref)
    if not key:
        raise ProviderNotConfigured(f"The secret {config.secret_ref or '(none)'} is not set on the server")
    if config.adapter != "brave":
        raise ProviderNotConfigured(f"Unknown search adapter '{config.adapter}'")
    return BraveSearch(key, storage_rights=bool(config.config.get("storage_rights")))


def fetcher():
    if _fetch_override:
        return _fetch_override()
    if get_settings().is_demo:
        from ..fixtures.demo_web import FixtureFetcher
        return FixtureFetcher()
    from ..providers.fetch import SafeFetcher
    return SafeFetcher()


def test_config(db: Session, config: ProviderConfig) -> dict:
    from .ai import make_llm

    if get_settings().is_demo:
        raise ValidationFailed("Demo mode never contacts external providers", "demo_mode")
    try:
        provider = make_search(config) if config.kind == "search" else make_llm(config)
        message = provider.test()
        config.status, config.last_error = "ok", None
    except AppError as exc:
        config.status, config.last_error, message = "error", exc.message, exc.message
    config.last_test_at = utcnow()
    return {"ok": config.status == "ok", "message": message}


def status(db: Session, org: Organization) -> list[dict]:
    """Truthful connection summary for the overview and settings pages."""
    demo = get_settings().is_demo
    out = []
    for kind, label in (("search", "Web search"), ("llm", "AI provider")):
        c = get_config(db, org.id, kind)
        if demo:
            out.append({"kind": kind, "label": label, "adapter": "fixture" if kind == "search" else "rules", "state": "demo", "detail": "Offline demo adapter; no network"})
        elif c is None or not c.enabled:
            out.append({"kind": kind, "label": label, "adapter": None, "state": "not-configured",
                        "detail": "Built-in rules are used" if kind == "llm" else "Only imported lists and given website addresses can be researched"})
        else:
            has_key = c.adapter == "rules" or bool(resolve_secret(c.secret_ref))
            state = "missing-secret" if not has_key else c.status
            detail = c.last_error or ("The secret is not set on the server" if not has_key else f"Last tested {c.last_test_at:%Y-%m-%d %H:%M} UTC" if c.last_test_at else "Not tested yet")
            if kind == "llm" and c.adapter != "rules" and not (org.settings or {}).get("external_ai_allowed"):
                state, detail = "blocked", "External AI processing is switched off for this organization"
            out.append({"kind": kind, "label": label, "adapter": c.adapter, "state": state, "detail": detail})
    return out
