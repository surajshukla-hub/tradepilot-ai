"""Adapters against stub servers and recorded response shapes. Nothing here contacts a real provider."""
from __future__ import annotations

import datetime
import gzip
import http.server
import json
import ssl
import threading

import httpcore
import httpx
import httpx2
import pytest

from app.core.errors import (
    FetchBlocked,
    ProviderAuthError,
    ProviderBadRequest,
    ProviderInvalidOutput,
    ProviderNotConfigured,
    ProviderQuota,
    ProviderTransient,
    SendRejected,
    UncertainDispatch,
)
from app.providers import fetch
from app.providers.llm.base import TaskRequest
from app.providers.llm.tasks import ReplyClassification
from app.providers.search.brave import BraveSearch


# --- A09 SSRF -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost/", "http://10.0.0.5/", "http://192.168.1.1/", "http://172.16.0.1/", "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[fd00::1]/",
                                 "http://[fe80::1]/", "http://[64:ff9b::7f00:1]/", "http://[2002:7f00:1::]/", "http://2130706433/", "http://0x7f.1/", "http://127.1/", "http://intranet/", "http://db.internal/", "http://printer.local/", "http://example.com:22/", "http://example.com:5432/", "http://100.64.0.1/", "http://224.0.0.1/"])
def test_forbidden_destinations(url):
    with pytest.raises(FetchBlocked) as e:
        fetch.check_url(url)
    assert e.value.code == "ssrf_blocked"


@pytest.mark.parametrize("answers", [["127.0.0.1"], ["93.184.216.34", "10.0.0.1"], ["::1"], ["169.254.169.254"]])
def test_names_that_resolve_to_private_addresses(monkeypatch, answers):
    monkeypatch.setattr(fetch.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (x, 80)) for x in answers])
    with pytest.raises(FetchBlocked, match="private"):
        fetch.PinnedBackend().connect_tcp("innocent.example.com", 80)


def test_dns_rebinding_cannot_change_the_checked_address(monkeypatch):
    lookups, connected = iter([["93.184.216.34"], ["127.0.0.1"]]), []
    monkeypatch.setattr(fetch.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (x, 80)) for x in next(lookups)])
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", lambda self, host, *a: connected.append(host) or (_ for _ in ()).throw(httpcore.ConnectError()))
    with pytest.raises(httpcore.ConnectError):
        fetch.PinnedBackend().connect_tcp("rebind.example.com", 80)
    assert connected == ["93.184.216.34"], "the socket goes to the address that was checked, with no second lookup"


class Site(http.server.BaseHTTPRequestHandler):
    routes: dict = {}

    def do_GET(self):
        status, headers, body = self.routes.get(self.path, (404, {"Content-Type": "text/plain"}, b""))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass


@pytest.fixture
def site(database, monkeypatch):
    """A local server that stands in for shop.example.com. Only the last connection step is replaced."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    local_port, real = server.server_address[1], httpcore.SyncBackend.connect_tcp

    class Local(fetch.PinnedBackend):
        def connect_tcp(self, host, port, **k):
            fetch.check_url(f"http://{host}:{port}/")
            return real(httpcore.SyncBackend(), "127.0.0.1", local_port, **k)
    html = {"Content-Type": "text/html; charset=utf-8"}
    Site.routes = {"/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: *\nDisallow: /private"), "/": (200, html, "<title>Üdv</title>".encode()), "/private/x": (200, html, b"x"), "/in": (302, {"Location": "http://169.254.169.254/latest"}, b""),
                   "/loop": (302, {"Location": "/loop"}, b""), "/file": (302, {"Location": "file:///etc/passwd"}, b""), "/zip": (200, {"Content-Type": "application/zip"}, b"PK"), "/big": (200, html, b"a" * 3_000_000),
                   "/bomb": (200, {**html, "Content-Encoding": "gzip"}, gzip.compress(b"\0" * 50_000_000)), "/gz": (200, {**html, "Content-Encoding": "gzip"}, gzip.compress(b"<p>ok</p>")), "/hop": (302, {"Location": "http://shop.example.com/"}, b"")}
    f = fetch.SafeFetcher(backend=Local())
    yield f
    f.close()
    server.shutdown()


def test_fetcher_happy_path_and_limits(site):
    base = "http://shop.example.com"
    assert "Üdv" in site.fetch(base + "/").text and site.fetch(base + "/gz").text == "<p>ok</p>" and site.fetch(base + "/hop").url == base + "/"
    assert site.fetch(base + "/none").status == 404
    for path, code in (("/private/x", "robots_disallowed"), ("/in", "ssrf_blocked"), ("/loop", "too_many_redirects"), ("/zip", "unsupported_type"), ("/big", "too_large"), ("/bomb", "too_large")):
        with pytest.raises(FetchBlocked) as e:
            site.fetch(base + path)
        assert e.value.code == code, path
    with pytest.raises(Exception, match="http"):
        site.fetch(base + "/file")


# --- Brave Search -------------------------------------------------------------------------------------------------------------------
def brave(handler):
    return BraveSearch("test-key", transport=httpx.MockTransport(handler))


def test_brave_request_and_result():
    seen = {}

    def handler(r):
        seen.update(url=str(r.url), key=r.headers["X-Subscription-Token"])
        return httpx.Response(200, json={"web": {"results": [{"title": "<strong>Shop</strong>", "url": "https://shop.example/", "description": "We <b>sell</b>"}, {"title": "no url"}]}})
    got = brave(handler).search("towels", country="hu", language="en", count=50)
    assert seen["url"].startswith("https://api.search.brave.com/res/v1/web/search?") and "count=20" in seen["url"] and "country=HU" in seen["url"] and seen["key"] == "test-key" and "test-key" not in seen["url"]
    assert [(r.title, r.snippet) for r in got.results] == [("Shop", "We sell")]
    assert brave(lambda r: httpx.Response(200, json={"query": {}})).search("x", country=None, language=None, count=1).results == []


@pytest.mark.parametrize("status,error", [(401, ProviderAuthError), (403, ProviderAuthError), (429, ProviderQuota), (402, ProviderQuota), (422, ProviderBadRequest), (500, ProviderTransient), (302, ProviderBadRequest)])
def test_brave_errors(status, error):
    with pytest.raises(error):
        brave(lambda r: httpx.Response(status)).search("x", country=None, language=None, count=1)


def test_brave_timeout_and_garbage():
    def slow(r):
        raise httpx.ReadTimeout("slow")
    with pytest.raises(ProviderTransient):
        brave(slow).search("x", country=None, language=None, count=1)
    with pytest.raises(ProviderInvalidOutput):
        brave(lambda r: httpx.Response(200, text="<html>")).search("x", country=None, language=None, count=1)


# --- Anthropic and OpenAI -------------------------------------------------------------------------------------------------------------------
GOOD = {"label": "interested", "confidence": 0.9, "evidence": "we are interested", "summary": None, "questions": []}
REQ = TaskRequest("reply_classify", "1", "Classify.", {"untrusted": {"text": "hi"}}, ReplyClassification)


def anthropic_body(text, stop="end_turn"):
    return {"id": "m", "type": "message", "role": "assistant", "model": "test-model-1", "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 11, "output_tokens": 7}}


def openai_body(text, status="completed", kind="output_text"):
    part = {"type": "refusal", "refusal": text} if kind == "refusal" else {"type": "output_text", "text": text, "annotations": []}
    return {"id": "r", "object": "response", "created_at": 1, "model": "test-model-1", "status": status, "output": [{"id": "o", "type": "message", "role": "assistant", "status": status, "content": [part]}], "parallel_tool_calls": False, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}


def make(name, handler, model="test-model-1"):
    from app.providers.llm.remote import AnthropicProvider, OpenAIProvider
    return {"anthropic": AnthropicProvider, "openai": OpenAIProvider}[name]("k", model, http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))


@pytest.mark.parametrize("name,body", [("anthropic", anthropic_body), ("openai", openai_body)])
def test_llm_success_and_request_shape(name, body):
    seen = {}

    def handler(r):
        seen.update(json.loads(r.content))
        return httpx2.Response(200, json=body(json.dumps(GOOD)))
    r = make(name, handler).run(REQ)
    assert r.status == "ok" and r.data == GOOD and (r.input_tokens, r.output_tokens) == (11, 7)
    fmt = seen["output_config"]["format"] if name == "anthropic" else seen["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False and set(fmt["schema"]["required"]) == set(GOOD) and "minimum" not in json.dumps(fmt)
    assert "tools" not in seen or seen["tools"] == []
    if name == "openai":
        assert seen["store"] is False


@pytest.mark.parametrize("name,body,status", [("anthropic", anthropic_body("", "refusal"), "refused"), ("anthropic", anthropic_body('{"la', "max_tokens"), "truncated"), ("anthropic", anthropic_body("not json"), "invalid"), ("openai", openai_body("no", kind="refusal"), "refused"),
                                              ("openai", openai_body('{"la', status="incomplete"), "truncated"), ("openai", openai_body("not json"), "invalid")])
def test_llm_unusable_answers_have_a_status(name, body, status):
    assert make(name, lambda r: httpx2.Response(200, json=body)).run(REQ).status == status


@pytest.mark.parametrize("name", ["anthropic", "openai"])
@pytest.mark.parametrize("status,error", [(401, ProviderAuthError), (404, ProviderBadRequest), (429, ProviderQuota), (400, ProviderBadRequest), (500, ProviderTransient)])
def test_llm_errors(name, status, error):
    with pytest.raises(error):
        make(name, lambda r: httpx2.Response(status, json={"error": {"type": "x", "message": "secret detail"}})).run(REQ)


def test_llm_needs_a_model_name():
    with pytest.raises(ProviderNotConfigured):
        make("anthropic", lambda r: None, model="")


def test_every_task_schema_is_strict():
    from app.providers.llm.remote import strict_schema
    from app.providers.llm.tasks import TASKS

    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False and set(node["required"]) == set(node["properties"])
            [check(v) for v in node.values()]
        elif isinstance(node, list):
            [check(v) for v in node]
    for model in TASKS.values():
        check(strict_schema(model))


def test_failing_ai_falls_back_visibly_and_counts_cost(database, db):
    from sqlalchemy import select

    from app.models import Organization, ProviderUsage
    from app.services import ai
    org = database["organization_id"]
    ai.set_provider_override(lambda: make("anthropic", lambda r: httpx2.Response(401, json={"error": {"message": "x"}})))
    r = ai.run_task(org, "reply_classify", {"untrusted": {"text": "We are interested"}})
    assert r.provider == "rules" and "Built-in rules were used" in r.notes[0]
    ai.set_provider_override(lambda: make("anthropic", lambda r: httpx2.Response(200, json=anthropic_body(json.dumps(GOOD)))))
    ai.run_task(org, "reply_classify", {"untrusted": {"text": "a@b.example"}})
    row = db.scalar(select(ProviderUsage).where(ProviderUsage.adapter == "anthropic", ProviderUsage.status == "ok"))
    assert row.cost_estimate is None, "unknown price is unknown, not free"
    db.get(Organization, org).settings = {"ai_prices": {"test-model-1": {"input": "3", "output": "15", "currency": "USD"}}}
    db.commit()
    ai.run_task(org, "reply_classify", {"untrusted": {"text": "x"}})
    rows = db.scalars(select(ProviderUsage.cost_estimate).where(ProviderUsage.adapter == "anthropic", ProviderUsage.status == "ok").order_by(ProviderUsage.created_at)).all()
    assert str(rows[1].normalize()) == "0.000138"


def test_external_ai_needs_organization_consent(database, db, monkeypatch):
    from app.core import config
    from app.models import Organization, ProviderConfig
    from app.services.ai import build_llm
    monkeypatch.setenv("TP_SECRET_AI", "k")
    cfg = ProviderConfig(kind="llm", adapter="anthropic", enabled=True, config={"model": "m"}, secret_ref="TP_SECRET_AI")
    org = db.get(Organization, database["organization_id"])
    assert build_llm(cfg, org) is None  # demo never uses a provider
    monkeypatch.setenv("TP_APP_MODE", "research")
    monkeypatch.delenv("TP_DEMO_PASSWORD")
    config.get_settings.cache_clear()
    assert build_llm(cfg, org) is None
    org.settings = {"external_ai_allowed": True}
    assert build_llm(cfg, org).name == "anthropic"


# --- SMTP and IMAP against local TLS servers --------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def tls(tmp_path_factory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.UTC)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(now - datetime.timedelta(1)).not_valid_after(now + datetime.timedelta(2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False).add_extension(x509.BasicConstraints(True, None), True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True).add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False).sign(key, hashes.SHA256()))
    d = tmp_path_factory.mktemp("tls")
    (d / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (d / "k.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server.load_cert_chain(d / "c.pem", d / "k.pem")
    return server, ssl.create_default_context(cafile=str(d / "c.pem"))


@pytest.fixture
def smtp(tls, database, monkeypatch):
    from aiosmtpd.controller import Controller
    from aiosmtpd.smtp import AuthResult

    from app.core.config import get_settings
    monkeypatch.setenv("TP_ALLOW_PRIVATE_MAIL_HOSTS", "true")
    get_settings.cache_clear()

    class Handler:
        box: list = []
        behaviour = None

        async def handle_RCPT(self, server, session, envelope, address, options):
            if self.behaviour in ("550", "450"):
                return f"{self.behaviour} no such user"
            envelope.rcpt_tos.append(address)
            return "250 OK"

        async def handle_DATA(self, server, session, envelope):
            if self.behaviour == "554":
                return "554 refused"
            self.box.append(envelope)
            if self.behaviour == "drop":  # accepted, but the answer never arrives
                server.transport.abort()
            return "250 queued"
    h = Handler()
    h.box = []
    auth = lambda server, session, envelope, mechanism, data: AuthResult(success=data.password == b"pw", handled=False)  # noqa: E731
    c = Controller(h, hostname="127.0.0.1", port=0, tls_context=tls[0], require_starttls=True, auth_required=True, authenticator=auth)
    from socket import socket
    with socket() as s:
        s.bind(("127.0.0.1", 0))
        c.port = s.getsockname()[1]
    c.start()
    yield h, c.port, tls[1]
    c.stop()


def mailbox(port, ctx, secret="pw", **over):
    from app.providers.email.smtp_imap import SmtpImapMailbox
    return SmtpImapMailbox({"smtp_host": "localhost", "smtp_port": port, "smtp_security": "starttls", "imap_host": "localhost", "imap_port": port, "imap_security": "tls", "username": "u", "auth": "password", "sent_folder": "Sent", **over}, secret, ssl_context=ctx, timeout=5)


def message():
    from app.models import CampaignItem
    from app.services.dispatch import compose
    return compose({"sender": {"name": "Example, Trade", "from": "a@x.example", "reply_to": "r@x.example"}, "recipient": {"address": "b@y.example"}, "subject": "Üdvözlet", "body": "Szép napot\n.\nvége"}, CampaignItem(message_id="<id-1@x.example>"))


def test_smtp_delivers_over_verified_tls(smtp):
    from email import message_from_bytes, policy
    h, port, ctx = smtp
    assert "queued" in mailbox(port, ctx).send(message())
    m = message_from_bytes(h.box[0].content, policy=policy.default)
    assert m["Message-ID"] == "<id-1@x.example>" and m["Subject"] == "Üdvözlet" and "vége" in m.get_content() and h.box[0].rcpt_tos == ["b@y.example"]


def test_smtp_outcomes_are_classified(smtp):
    h, port, ctx = smtp
    for behaviour, code, transient in (("550", "recipient_refused", False), ("450", "recipient_refused", True), ("554", "content_refused", False)):
        h.behaviour = behaviour
        with pytest.raises(SendRejected) as e:
            mailbox(port, ctx).send(message())
        assert (e.value.code, e.value.transient) == (code, transient)
    h.behaviour = "drop"
    with pytest.raises(UncertainDispatch):
        mailbox(port, ctx).send(message())
    assert len(h.box) == 1, "the server did accept it, so a retry would have been a duplicate"
    with pytest.raises(SendRejected) as e:
        mailbox(port, ctx, secret="wrong").send(message())
    assert e.value.code == "auth_failed" and e.value.scope == "mailbox"
    with pytest.raises(SendRejected) as e:
        mailbox(port, ssl.create_default_context()).send(message())
    assert e.value.code == "tls_failed"
    with pytest.raises(SendRejected) as e:
        mailbox(1, ctx).send(message())
    assert e.value.code == "connect_failed" and e.value.transient


def test_mail_host_rules(database):
    from app.core.errors import ValidationFailed
    from app.providers.email.smtp_imap import validate_config
    good = {"smtp_host": "smtp.example.com", "imap_host": "imap.example.com", "username": "u"}
    assert validate_config(good)["smtp_port"] == 587
    for bad in ({"smtp_port": 25}, {"smtp_security": "none"}, {"smtp_host": "a b"}, {"imap_port": 143}, {"username": ""}):
        with pytest.raises(ValidationFailed):
            validate_config({**good, **bad})
    with pytest.raises(SendRejected) as e:
        mailbox(587, None, smtp_host="localhost").send(message())
    assert e.value.code == "bad_host"


class ImapServer(threading.Thread):
    """Just enough IMAP4rev1 for the commands the adapter uses."""

    def __init__(self, ctx, mails, validity=7):
        super().__init__(daemon=True)
        import socket
        self.mails, self.validity, self.log = mails, validity, []
        self.sock = ctx.wrap_socket(socket.create_server(("127.0.0.1", 0)), server_side=True)
        self.port = self.sock.getsockname()[1]

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        f = conn.makefile("rwb")

        def out(s):
            f.write(s if isinstance(s, bytes) else s.encode() + b"\r\n")
            f.flush()
        out("* OK ready")
        for line in f:
            tag, _, cmd = line.decode().strip().partition(" ")
            self.log.append(cmd)
            up = cmd.upper()
            if up.startswith("CAPABILITY"):
                out("* CAPABILITY IMAP4rev1")
            elif up.startswith("LOGIN") and "wrong" in cmd:
                out(f"{tag} NO bad")
                continue
            elif up.startswith("EXAMINE"):
                out(f"* {len(self.mails)} EXISTS")
                out(f"* OK [UIDVALIDITY {self.validity}] ok")
            elif up.startswith("UID SEARCH HEADER"):
                out("* SEARCH " + ("3" if "found" in cmd else ""))
            elif up.startswith("UID SEARCH"):
                start = int(cmd.split("UID ")[-1].split(":")[0])
                hits = [u for u in self.mails if u >= start] or [max(self.mails)]  # "n:*" always returns the last message
                out("* SEARCH " + " ".join(map(str, hits)))
            elif "RFC822.SIZE" in up:
                uid = int(cmd.split()[2])
                out(f"* 1 FETCH (UID {uid} RFC822.SIZE {len(self.mails[uid])})")
            elif "BODY.PEEK[]" in up:
                raw = self.mails[int(cmd.split()[2])]
                out(f"* 1 FETCH (BODY[] {{{len(raw)}}}\r\n".encode() + raw + b")\r\n")
            elif up.startswith("LOGOUT"):
                out("* BYE")
                out(f"{tag} OK")
                return
            out(f"{tag} OK done")


def test_imap_sync_is_read_only_incremental_and_handles_uidvalidity(tls, smtp):
    s = ImapServer(tls[0], {3: b"From: a@x.example\r\nSubject: one\r\n\r\nbody", 8: b"From: b@x.example\r\nSubject: two\r\n\r\nbody"})
    s.start()
    box = mailbox(s.port, tls[1])
    validity, mails = box.fetch("INBOX", None, 0, 50)
    assert validity == 7 and [m.uid for m in mails] == [3, 8] and b"Subject: two" in mails[1].raw
    assert box.fetch("INBOX", 7, 8, 50)[1] == [], "the last message is not fetched again"
    assert [m.uid for m in box.fetch("INBOX", 6, 99, 50)[1]] == [3, 8], "a new UIDVALIDITY restarts the folder"
    assert box.lookup_sent("<found@x>") is True and box.lookup_sent("<none@x>") is False
    with pytest.raises(ProviderAuthError):
        mailbox(s.port, tls[1], secret="wrong").fetch("INBOX", None, 0, 5)
    assert not any(w in " ".join(s.log).upper() for w in ("STORE", "DELETE", "EXPUNGE", "MOVE", "COPY", " SELECT"))


def test_live_gate_with_smtp_adapter_blocks_without_every_switch(owner, work, db, monkeypatch):
    """A demo installation can never use the real adapter, whatever a mailbox row says."""
    from flows import sent_flow
    from sqlalchemy import update

    from app.models import Mailbox
    db.execute(update(Mailbox).values(adapter="smtp_imap", secret_ref="TP_SECRET_MAIL"))
    db.commit()
    monkeypatch.setenv("TP_SECRET_MAIL", "x")
    with pytest.raises(AssertionError, match="nothing_sendable"):
        sent_flow(owner, work, db)
