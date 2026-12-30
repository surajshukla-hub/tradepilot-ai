"""Brave Search API adapter (https://api-dashboard.search.brave.com/documentation/services/web-search).

The general terms allow only transient storage of results. They are cached or kept only when the operator states that
the plan includes storage rights."""
from __future__ import annotations

import re

import httpx

from ...core.errors import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderInvalidOutput,
    ProviderQuota,
    ProviderTransient,
)
from ...db.base import utcnow
from .base import SearchResponse, SearchResult

ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
_TAG = re.compile(r"<[^>]+>")


class BraveSearch:
    name = "brave"

    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None, *, storage_rights: bool = False):
        self._key = api_key
        self.may_store = storage_rights
        self._transport = transport

    def search(self, query: str, *, country: str | None, language: str | None, count: int) -> SearchResponse:
        params: dict[str, str | int] = {"q": query[:400], "count": max(1, min(count, 20)), "text_decorations": "false",
                                        "safesearch": "moderate"}
        if country:
            params["country"] = country.upper()
        if language:
            params["search_lang"] = language.lower()
        try:
            with httpx.Client(timeout=15, transport=self._transport, follow_redirects=False) as client:
                r = client.get(ENDPOINT, params=params,
                               headers={"X-Subscription-Token": self._key, "Accept": "application/json"})
        except httpx.TimeoutException as exc:
            raise ProviderTransient("The search provider timed out", "provider_timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderTransient("The search provider could not be reached") from exc
        if r.status_code in (401, 403):
            raise ProviderAuthError("The search provider rejected the API key or plan")
        if r.status_code in (402, 429):
            raise ProviderQuota("The search provider's rate limit or plan quota is reached")
        if r.status_code in (400, 404, 422):
            raise ProviderBadRequest("The search provider rejected the query parameters")
        if r.status_code >= 500:
            raise ProviderTransient(f"The search provider returned an error ({r.status_code})")
        if r.status_code != 200:
            raise ProviderBadRequest(f"Unexpected response from the search provider ({r.status_code})")
        try:
            raw = (r.json().get("web") or {}).get("results") or []
            results = [SearchResult(title=_TAG.sub("", str(x.get("title", "")))[:300], url=str(x["url"]),
                                    snippet=_TAG.sub("", str(x.get("description", "")))[:600], rank=i + 1,
                                    language=x.get("language"))
                       for i, x in enumerate(raw) if isinstance(x, dict) and x.get("url")]
        except (ValueError, AttributeError, TypeError) as exc:
            raise ProviderInvalidOutput("The search provider returned an unreadable response") from exc
        return SearchResponse(self.name, results, utcnow())

    def test(self) -> str:
        found = self.search("textile wholesaler", country=None, language="en", count=1)
        return f"Connected; {len(found.results)} result returned"
