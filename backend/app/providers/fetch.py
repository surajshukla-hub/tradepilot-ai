"""Restricted fetcher for public web pages.

The destination is validated at connect time and the socket is opened to the exact address that was
checked, so DNS rebinding between check and use is not possible. Redirects are followed by hand and every
hop is validated again. No credentials, cookies, proxies or scripts are involved.
"""
from __future__ import annotations

import ipaddress
import socket
import ssl
import threading
import time
import urllib.robotparser
import zlib
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import certifi
import httpcore

from ..core.config import get_settings
from ..core.errors import FetchBlocked, ProviderTransient
from ..services.textutil import normalize_url

ALLOWED_TYPES = {"text/html", "application/xhtml+xml", "text/plain", "application/pdf"}
ALLOWED_PORTS = {80, 443}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


@dataclass
class Page:
    url: str
    status: int
    content_type: str
    body: bytes
    adapter: str
    charset: str | None = None
    headers: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.body.decode(self.charset or "utf-8", errors="replace")


def is_public_address(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if embedded is None and ip in _NAT64:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public_address(str(embedded))
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_loopback
                                 or ip.is_link_local or ip.is_private)


def resolve_public(host: str, port: int) -> list[str]:
    """Every address the name resolves to must be public; one private answer rejects the host."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise FetchBlocked(f"The host name {host} could not be resolved", "dns_failure") from exc
    addresses = list(dict.fromkeys(str(i[4][0]) for i in infos))
    if not addresses or not all(is_public_address(a) for a in addresses):
        raise FetchBlocked("The address points to a private, local or reserved network", "ssrf_blocked")
    return addresses


class PinnedBackend(httpcore.SyncBackend):
    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        name = host.decode() if isinstance(host, bytes) else host
        if port not in ALLOWED_PORTS:
            raise FetchBlocked(f"Port {port} is not allowed", "ssrf_blocked")
        last: Exception | None = None
        for address in resolve_public(name, port)[:3]:
            try:
                return super().connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last = exc
        raise last or httpcore.ConnectError("No address could be reached")

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise FetchBlocked("Unix sockets are not allowed", "ssrf_blocked")


def check_url(url: str) -> str:
    url = normalize_url(url)
    parts = urlsplit(url)
    if (parts.port or {"http": 80, "https": 443}[parts.scheme]) not in ALLOWED_PORTS:
        raise FetchBlocked("Only the standard web ports are allowed", "ssrf_blocked")
    host = parts.hostname or ""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        # Rejects decimal/octal/hex spellings of addresses such as 2130706433 or 0x7f.1
        if "." not in host or host.rsplit(".", 1)[-1].isdigit() or host.rsplit(".", 1)[-1].startswith("0x"):
            raise FetchBlocked("This host name is not a public web site", "ssrf_blocked") from None
        if host.endswith((".local", ".internal", ".localhost", ".lan", ".home.arpa")):
            raise FetchBlocked("This host name is reserved for internal networks", "ssrf_blocked") from None
    else:
        if not is_public_address(str(literal)):
            raise FetchBlocked("The address points to a private, local or reserved network", "ssrf_blocked")
    return url


class SafeFetcher:
    adapter = "http"

    def __init__(self, backend: httpcore.NetworkBackend | None = None, ssl_context: ssl.SSLContext | None = None):
        self.s = get_settings()
        self.pool = httpcore.ConnectionPool(
            ssl_context=ssl_context or ssl.create_default_context(cafile=certifi.where()),
            max_connections=4, keepalive_expiry=5, network_backend=backend or PinnedBackend())
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self.pool.close()

    def _wait(self, host: str) -> None:
        with self._lock:
            due = self._last.get(host, 0) + self.s.fetch_host_delay_seconds
            now = time.monotonic()
            self._last[host] = max(due, now)
        if due > now:
            time.sleep(due - now)

    def _robots_allow(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            parser: Any = urllib.robotparser.RobotFileParser()
            try:
                page = self._get(origin + "/robots.txt", {"text/plain", "text/html"}, limit=200_000)
                if page.status in (401, 403):
                    parser.disallow_all = True
                elif page.status >= 500:
                    parser.disallow_all = True  # conservative: the site cannot currently state its policy
                elif page.status >= 400:
                    parser = None
                else:
                    parser.parse(page.text.splitlines())
            except FetchBlocked as exc:
                if exc.code in ("ssrf_blocked", "dns_failure"):
                    raise
                parser = None
            self._robots[origin] = parser
        rules = self._robots[origin]
        return rules is None or rules.can_fetch(self.s.fetch_user_agent, url)

    def fetch(self, url: str) -> Page:
        url = check_url(url)
        if self.s.fetch_respect_robots and not self._robots_allow(url):
            raise FetchBlocked("The site's robots.txt does not permit this page", "robots_disallowed")
        return self._get(url, ALLOWED_TYPES, limit=self.s.fetch_max_bytes, robots=self.s.fetch_respect_robots)

    def _get(self, url: str, types: set[str], *, limit: int, robots: bool = False) -> Page:
        for _hop in range(self.s.fetch_max_redirects + 1):
            url = check_url(url)
            parts = urlsplit(url)
            self._wait(parts.hostname or "")
            t = self.s.fetch_timeout_seconds
            request: dict[str, Any] = {"headers": {"User-Agent": self.s.fetch_user_agent, "Accept-Encoding": "gzip, identity",
                                   "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.8,text/plain;q=0.5"},
                       "extensions": {"timeout": {"connect": t, "read": t, "write": t, "pool": t}}}
            deadline = time.monotonic() + 3 * t
            try:
                with self.pool.stream("GET", url, **request) as r:
                    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in r.headers}
                    if r.status in (301, 302, 303, 307, 308) and headers.get("location"):
                        target = check_url(urljoin(url, headers["location"]))
                        if robots and urlsplit(target).netloc != parts.netloc and not self._robots_allow(target):
                            raise FetchBlocked("The redirect target's robots.txt does not permit this page",
                                               "robots_disallowed")
                        url = target
                        continue
                    kind, _, params = headers.get("content-type", "").partition(";")
                    kind = kind.strip().lower()
                    if r.status < 400 and kind not in types:
                        raise FetchBlocked(f"Content type '{kind or 'unknown'}' is not supported", "unsupported_type")
                    body = self._read(r, headers.get("content-encoding", ""), limit, deadline)
                    charset = params.partition("charset=")[2].strip(" \"'").split(";")[0] or None
                    try:
                        "".encode(charset or "utf-8")
                    except LookupError:
                        charset = None
                    return Page(url, r.status, kind, body, self.adapter, charset, headers)
            except (httpcore.TimeoutException, httpcore.NetworkError, httpcore.ProtocolError) as exc:
                raise ProviderTransient(f"The page could not be loaded ({type(exc).__name__})", "fetch_failed") from exc
            except ssl.SSLError as exc:
                raise FetchBlocked("The site's TLS certificate is not valid", "tls_error") from exc
        raise FetchBlocked("Too many redirects", "too_many_redirects")

    @staticmethod
    def _read(response, encoding: str, limit: int, deadline: float) -> bytes:
        encoding = encoding.strip().lower()
        if encoding not in ("", "identity", "gzip"):
            raise FetchBlocked(f"Unsupported content encoding '{encoding}'", "unsupported_type")
        inflate = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
        out, raw = bytearray(), 0
        for chunk in response.iter_stream():
            raw += len(chunk)
            if inflate:
                try:
                    chunk = inflate.decompress(chunk, limit - len(out) + 1)
                except zlib.error as exc:
                    raise FetchBlocked("The compressed response is damaged", "unsupported_type") from exc
            out += chunk
            if len(out) > limit or raw > limit or (inflate and inflate.unconsumed_tail):
                raise FetchBlocked("The page is larger than the configured limit", "too_large")
            if time.monotonic() > deadline:
                raise ProviderTransient("The page took too long to download", "fetch_failed")
        return bytes(out)
