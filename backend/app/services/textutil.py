"""Normalization used by discovery, import and entity resolution."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..core.errors import ValidationFailed

COUNTRIES = {
    "HU": ["hungary", "magyarország", "ungarn", "budapest", "győr", "szeged", "debrecen", "pécs"],
    "AT": ["austria", "österreich", "ausztria", "vienna", "wien", "graz", "linz"],
    "DE": ["germany", "deutschland", "németország", "berlin", "hamburg", "munich", "münchen", "köln"],
    "IN": ["india", "indien", "mumbai", "delhi", "kolkata", "panipat", "karur", "kanpur", "chennai", "jaipur"],
    "PL": ["poland", "polska", "warsaw", "warszawa", "łódź"], "CZ": ["czechia", "czech republic", "česko", "prague", "praha"],
    "SK": ["slovakia", "slovensko", "bratislava"], "RO": ["romania", "românia", "bucharest", "cluj"],
    "SI": ["slovenia", "slovenija", "ljubljana"], "HR": ["croatia", "hrvatska", "zagreb"],
    "IT": ["italy", "italia", "milan", "milano", "rome"], "FR": ["france", "paris", "lyon"],
    "ES": ["spain", "españa", "madrid", "barcelona"], "NL": ["netherlands", "nederland", "amsterdam", "rotterdam"],
    "BE": ["belgium", "belgië", "belgique", "brussels", "antwerp"], "PT": ["portugal", "lisbon", "porto"],
    "GB": ["united kingdom", "england", "london", "scotland"], "SE": ["sweden", "sverige", "stockholm"],
    "DK": ["denmark", "danmark", "copenhagen"], "FI": ["finland", "suomi", "helsinki"], "IE": ["ireland", "dublin"],
    "CH": ["switzerland", "schweiz", "zurich", "zürich"], "TR": ["turkey", "türkiye", "istanbul", "denizli"],
    "BD": ["bangladesh", "dhaka"], "PK": ["pakistan", "karachi", "faisalabad"], "CN": ["china", "shanghai", "guangzhou"],
    "VN": ["vietnam", "hanoi"], "US": ["united states", "usa", "new york"], "GR": ["greece", "athens"], "BG": ["bulgaria", "sofia"],
}
_LEGAL = re.compile(
    r"\b(kft|zrt|nyrt|bt|gmbh|ag|kg|ohg|ltd|limited|pvt|private|llp|llc|inc|corp|co|sp z o o|s r o|sro|srl|spa|sa|bv|nv|oy|ab|as|plc)\b"
)
_TRACKING = {"gclid", "fbclid", "mc_cid", "mc_eid", "msclkid", "igshid"}


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def normalize_name(name: str) -> str:
    text = re.sub(r"[^\w\s]", " ", fold(name).replace(".", ""))
    stripped = re.sub(r"\s+", " ", _LEGAL.sub(" ", text)).strip()
    return stripped or re.sub(r"\s+", " ", text).strip()


def normalize_country(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip()
    if len(v) == 2 and v.isalpha():
        return "GB" if v.upper() == "UK" else v.upper()
    low = v.lower()
    for code, names in COUNTRIES.items():
        if low in names:
            return code
    return None


def find_country(text: str) -> tuple[str, str] | None:
    """Return (code, matched text) when exactly one country is named; ambiguity stays unknown."""
    hits: dict[str, str] = {}
    low = text.lower()
    for code, names in COUNTRIES.items():
        for name in names:
            m = re.search(rf"\b{re.escape(name)}\b", low)
            if m:
                hits.setdefault(code, text[m.start():m.end()])
    return next(iter(hits.items())) if len(hits) == 1 else None


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise ValidationFailed("This is not a valid web address", "bad_url") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValidationFailed("Only http and https addresses are accepted", "bad_url")
    if parts.username or parts.password:
        raise ValidationFailed("Addresses containing credentials are not accepted", "bad_url")
    try:
        host = parts.hostname.lower().rstrip(".").encode("idna").decode() if ":" not in parts.hostname else f"[{parts.hostname}]"
    except UnicodeError as exc:
        raise ValidationFailed("This is not a valid host name", "bad_url") from exc
    default = {"http": 80, "https": 443}[parts.scheme.lower()]
    netloc = host if port in (None, default) else f"{host}:{port}"
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if k.lower() not in _TRACKING and not k.lower().startswith("utm_")])
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", query, ""))


def domain_of(url: str) -> str:
    try:
        host = urlsplit(url if "://" in url else "https://" + url).hostname or ""
    except ValueError:  # malformed input such as an unmatched bracket names no host
        return ""
    return host.lower().removeprefix("www.")


def sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")


EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$")


def valid_email(address: str) -> bool:
    return bool(EMAIL_RE.match(address or "")) and ".." not in address


ROLE_MAILBOXES = {
    "procurement": {"procurement", "purchasing", "sourcing", "beszerzes", "einkauf", "buying"},
    "sales": {"sales", "export", "ertekesites", "vertrieb", "verkauf", "trade"},
    "general": {"info", "office", "contact", "hello", "iroda", "kontakt", "mail", "enquiry", "enquiries", "inquiry"},
    "support": {"support", "help", "helpdesk", "service", "ugyfelszolgalat", "complaints", "panasz"},
    "privacy": {"privacy", "dpo", "gdpr", "adatvedelem", "datenschutz", "legal"},
    "jobs": {"jobs", "careers", "hr", "karrier", "recruitment", "bewerbung"},
}


def classify_address(address: str) -> tuple[str, str]:
    """(holder_type, purpose suggested by the mailbox name). A name-like mailbox is treated as a person's."""
    local = fold(address.split("@")[0])
    for purpose, names in ROLE_MAILBOXES.items():
        if local in names or any(local.startswith(n + sep) for n in names for sep in ".-_"):
            return "organizational", purpose
    if re.fullmatch(r"[a-z]+[._][a-z]+", local):
        return "individual", "unknown"
    return "uncertain", "unknown"


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]{2,}", fold(text))
