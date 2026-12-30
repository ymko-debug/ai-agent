"""Read-only page fetch for research (30 Dec 2026, Ruslana's word).

Loosen reading, not citing: the agent may open a public page and read
its text, but figures still need primary sources. Safety: http/https
only, every redirect re-validated, hosts resolving to private /
loopback / link-local / reserved addresses refused (SSRF guard),
response size and returned text capped, no forms, no login, no cookies.
Residual risk: DNS rebinding between check and connect is not fully
closed by a plain requests call; acceptable for read-only GET of
public pages, named here honestly.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import requests

MAX_BYTES = 2_000_000
DEFAULT_CHARS = 12_000
MAX_CHARS = 30_000
_ALLOWED_TYPES = ("text/html", "text/plain", "application/json",
                  "application/xml", "text/xml", "application/xhtml+xml")
_HEADERS = {"User-Agent": "personal-research-agent (read-only fetch)"}


class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in ("p", "br", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data):
        if not self._skip_depth and data.strip():
            self.parts.append(data.strip())


def html_to_text(raw: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(raw or "")
    except Exception:
        return re.sub(r"<[^>]+>", " ", raw or "")
    text = "\n".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _host_is_public(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast
                or ip.is_unspecified):
            return False
    return True


def validate_public_url(url: str) -> str | None:
    """Error text, or None when the URL is a public http/https address."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return "fetch_url: тільки http/https адреси."
    if not parsed.hostname:
        return "fetch_url: нема хоста в адресі."
    if parsed.username or parsed.password:
        return "fetch_url: адреси з логіном/паролем не відкриваю."
    if not _host_is_public(parsed.hostname):
        return ("fetch_url: хост не публічний або не резолвиться "
                f"({parsed.hostname}); не відкриваю.")
    return None


def fetch_url(url: str, max_chars: int = DEFAULT_CHARS) -> str:
    """GET a public page, return extracted text with source URL first."""
    max_chars = max(500, min(int(max_chars or DEFAULT_CHARS), MAX_CHARS))
    current = (url or "").strip()
    for _ in range(4):  # initial + up to 3 redirects, each re-validated
        err = validate_public_url(current)
        if err:
            return err
        try:
            resp = requests.get(current, headers=_HEADERS, timeout=20,
                                allow_redirects=False, stream=True)
        except Exception as e:
            return f"fetch_url: сторінка недоступна ({e}). Цифр не вигадую."
        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location", "")
            resp.close()
            if not location:
                return "fetch_url: редірект без адреси."
            current = urljoin(current, location)
            continue
        if resp.status_code != 200:
            resp.close()
            return (f"fetch_url: HTTP {resp.status_code} для {current}. "
                    "Сторінку не прочитано; цифр не вигадую.")
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype not in _ALLOWED_TYPES:
            resp.close()
            return f"fetch_url: тип {ctype} не читаю (тільки текст/HTML/JSON/XML)."
        chunks, total = [], 0
        for chunk in resp.iter_content(65536):
            total += len(chunk)
            if total > MAX_BYTES:
                resp.close()
                return "fetch_url: сторінка більша за 2 МБ, не читаю цілком."
            chunks.append(chunk)
        resp.close()
        raw = b"".join(chunks).decode(resp.encoding or "utf-8", "replace")
        text = html_to_text(raw) if "html" in ctype or "<" in raw[:200] else raw.strip()
        if not text:
            return f"Source: {current}\n(сторінка без читабельного тексту)"
        clipped = text[:max_chars]
        note = (f"\n[обрізано до {max_chars} символів з {len(text)}]"
                if len(text) > max_chars else "")
        return f"Source: {current}\n{clipped}{note}"
    return "fetch_url: забагато редіректів."
