"""HTML to plain, numbered text blocks. Scripts, hidden elements and page furniture are dropped; nothing from
a page is ever executed or rendered as markup."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from .textutil import normalize_url, valid_email

MAX_BLOCKS, MAX_BLOCK = 60, 900
_USEFUL = re.compile(r"about|contact|product|catalog|company|impressum|kontakt|kapcsolat|rolunk|rólunk|termek|termék|uber-uns|über uns|sortiment", re.I)


@dataclass
class ParsedPage:
    title: str = ""
    language: str | None = None
    canonical: str | None = None
    blocks: list[dict] = field(default_factory=list)  # {"id","text","kind"}
    organization: dict | None = None
    title_block: str | None = None
    contacts: list[dict] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\x00", "")).strip()


def _jsonld_name(soup) -> str | None:
    for tag in soup.find_all("script", type="application/ld+json")[:5]:
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        for node in data if isinstance(data, list) else [data, *(data.get("@graph") or [])] if isinstance(data, dict) else []:
            if isinstance(node, dict) and str(node.get("@type")) in ("Organization", "Corporation", "LocalBusiness") and node.get("name"):
                return _clean(str(node["name"]))[:200]
    return None


def parse_html(html: str, base_url: str = "") -> ParsedPage:
    soup = BeautifulSoup(html, "html.parser")
    out = ParsedPage(title=_clean(soup.title.get_text() if soup.title else "")[:300])
    out.language = str((soup.html.get("lang") if soup.html else None) or "")[:2].lower() or None
    link = soup.find("link", rel="canonical")
    if link and link.get("href") and base_url:
        out.canonical = urljoin(base_url, str(link["href"]))
    org = _jsonld_name(soup)
    for tag in soup(["script", "style", "noscript", "iframe", "object", "embed", "svg", "template", "form", "nav"]):
        tag.decompose()
    for tag in soup.find_all(style=re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)) + soup.find_all(hidden=True):
        tag.decompose()

    def add(text: str, kind: str) -> str | None:
        text = _clean(text)[:MAX_BLOCK]
        if len(text) < 3 or len(out.blocks) >= MAX_BLOCKS or any(b["text"] == text for b in out.blocks):
            return None
        out.blocks.append({"id": f"B{len(out.blocks) + 1}", "text": text, "kind": kind})
        return out.blocks[-1]["id"]

    if org:
        out.organization = {"name": org, "block_id": add(f"Organization (page metadata): {org}", "metadata")}
    if out.title:
        out.title_block = add(out.title, "title")
        if out.title_block is None and out.blocks:
            out.title_block = out.blocks[0]["id"]
    heading = ""
    for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "address", "dd"]):
        if el.name in ("p", "li", "td", "address", "dd") and el.find(["p", "li", "td"]):
            continue
        text = _clean(el.get_text(" "))
        if el.name.startswith("h"):
            heading = text[:120]
        for a in el.find_all("a", href=True):
            href = str(a["href"])
            if href.lower().startswith("mailto:"):
                address = unquote(href[7:].split("?")[0]).strip()
                if valid_email(address) and address not in [c["address"] for c in out.contacts]:
                    out.contacts.append({"kind": "email", "address": address, "label": heading or None,
                                         "context": _clean(f"{heading}: {text}")[:300]})
        # Addresses are kept only as contact records, not inside evidence text.
        add(re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "[address]", text), "heading" if el.name.startswith("h") else "text")
    if base_url:
        host = urlsplit(base_url).netloc
        for a in soup.find_all("a", href=True):
            target = urljoin(base_url, str(a["href"]))
            if urlsplit(target).netloc == host and _USEFUL.search(urlsplit(target).path + " " + a.get_text()):
                try:
                    target = normalize_url(target)
                except Exception:
                    continue
                if target != normalize_url(base_url) and target not in out.links:
                    out.links.append(target)
    return out
