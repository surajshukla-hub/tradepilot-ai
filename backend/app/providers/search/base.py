from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str
    rank: int
    language: str | None = None
    country: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class SearchResponse:
    provider: str
    results: list[SearchResult]
    retrieved_at: datetime


class SearchProvider(Protocol):
    name: str
    may_store: bool  # whether the provider's terms and the operator's plan allow results to be kept after a run

    def search(self, query: str, *, country: str | None, language: str | None, count: int) -> SearchResponse: ...

    def test(self) -> str: ...
