#!/usr/bin/env python3
"""ryoser.web — the low-data page engine: fetch, cache, parse, wrap.

Python standard library only. The reader never executes scripts or fetches images
or fonts; it may fetch a small, byte-capped set of stylesheets for terminal styling.
"""
from __future__ import annotations

import hashlib
import http.client
import http.cookiejar
import json
import os
import re
import socket
import ssl
import threading
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import (parse_qs, parse_qsl, quote, quote_plus, unquote, urlencode,
                          urljoin, urlparse, urlsplit, urlunsplit)
from urllib.request import Request, getproxies, proxy_bypass, urlopen

from . import adblock, css as cssmod

APP_NAME = "RYOSER"
VERSION = "0.9.1"
USER_AGENT = f"Ryoser/{VERSION}"
CONFIG = {"cookies": "persistent", "offline": False, "budget": 256 * 1024, "retries": 2,           # budget = max compressed bytes per page
          "user_agent": "", "accept_language": "en", "search_default": "", "search_engines": {}, "page_cache": True,
          "reader_css": True, "adblock": True, "adblock_domains": [], "adblock_keywords": []}
MAX_DECODED_BYTES = 3 * 1024 * 1024
TIMEOUT = 15                      # per-socket-operation: generous on purpose for slow, lossy links
MAX_REDIRECTS = 5
CACHE_MAX_FRESH = 3600            # never trust max-age beyond one hour
CACHE_MAX_FILES = 400
CACHE_MAX_BYTES = 40 * 1024 * 1024
DATA_DIR = Path(os.environ.get("RYOSER_HOME") or (Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "ryoser"))
CACHE_DIR = DATA_DIR / "cache"
SEARCH_URL = "https://html.duckduckgo.com/html/?q="

N, B, H, A, C, D, F = range(7)    # styles: normal bold heading link code dim form-control
STYLE_KEY = {N: "text", B: "bold", H: "accent", A: "link", C: "code", D: "dim",
             7: "site_text", 8: "site_heading", 9: "site_link", 10: "site_muted",
             11: "site_code", 12: "site_panel", 13: "site_border"}
CSS_TEXT, CSS_HEADING, CSS_LINK, CSS_MUTED, CSS_CODE, CSS_PANEL, CSS_BORDER = range(7, 14)


# ───────────────────────────── data model ─────────────────────────────

class Run(NamedTuple):
    text: str
    style: int
    link: Optional[int]           # 0-based index into Document.links


class Block(NamedTuple):
    kind: str                     # "p" wrapped text · "pre" verbatim · "hr"
    spaced: bool                  # blank line before
    indent: int
    prefix: str
    runs: list
    zone: int                     # bit 1 = boilerplate (nav/aside/…), bit 2 = main content


@dataclass
class Link:
    label: str
    url: str
    field: Optional[tuple] = None        # (form index, field index) for form controls


@dataclass(eq=False)
class Field:
    kind: str                       # text password hidden textarea checkbox radio select submit
    name: str = ""
    value: str = ""
    label: str = ""
    checked: bool = False
    options: list = field(default_factory=list)      # [(value, label)] for select
    placeholder: str = ""


@dataclass(eq=False)
class Form:
    action: str = ""
    method: str = "get"
    enctype: str = ""
    fields: list = field(default_factory=list)


def field_text(f: Field) -> str:
    """How a form control looks inside the page text."""
    if f.kind == "checkbox":
        return "[x]" if f.checked else "[ ]"
    if f.kind == "radio":
        return "(•)" if f.checked else "( )"
    if f.kind == "submit":
        return f"⟦ {f.label or f.value or 'Submit'} ⟧"
    if f.kind == "select":
        label = next((lab for val, lab in f.options if val == f.value), f.value)
        return f"‹{label or '—'} ▾›"
    body = ("•" * len(f.value)) if f.kind == "password" else (f.value or f.placeholder or "")
    multi = "\n" in body
    body = body.split("\n")[0]
    if len(body) > 36:
        body = body[:35] + "…"
    return "[" + (body + ("↵" if multi else "")).ljust(14, "_") + "]"


def update_field_display(doc: "Document", link_idx: int) -> None:
    """Re-render one control's text in place (after the user edits it)."""
    link = doc.links[link_idx]
    if not link.field:
        return
    f = doc.forms[link.field[0]].fields[link.field[1]]
    text = field_text(f)
    for block in doc.blocks:
        for i, run in enumerate(block.runs):
            if run.link == link_idx and run.style == F:
                block.runs[i] = run._replace(text=text)


def _multipart(pairs: list) -> tuple:
    import secrets
    boundary = "----ryoser" + secrets.token_hex(8)
    out = bytearray()
    for name, value in pairs:
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def build_form_request(form: Form, base_url: str, submit: Optional[Field] = None) -> tuple:
    """Per the HTML rules: returns (method, url, body, content_type)."""
    pairs = []
    for f in form.fields:
        if f.kind in ("text", "password", "hidden", "textarea", "select"):
            if f.name:
                pairs.append((f.name, f.value))
        elif f.kind in ("checkbox", "radio"):
            if f.checked and f.name:
                pairs.append((f.name, f.value or "on"))
        elif f.kind == "submit" and f is submit and f.name:
            pairs.append((f.name, f.value))
    action = urljoin(base_url, form.action) if form.action else base_url
    if form.method == "post":
        if "multipart" in form.enctype:
            body, ctype = _multipart(pairs)
        else:
            body, ctype = urlencode(pairs).encode(), "application/x-www-form-urlencoded"
        return "POST", urlunsplit(urlsplit(action)._replace(fragment="")), body, ctype
    p = urlsplit(action)
    return "GET", urlunsplit(p._replace(query=urlencode(pairs), fragment="")), None, ""


@dataclass(eq=False)
class Document:
    title: str
    url: str
    blocks: list
    links: list = field(default_factory=list)
    status: str = "LOCAL"
    content_type: str = "text/html"
    wire: int = 0
    source: str = "local"
    ms: int = 0
    loaded_at: float = field(default_factory=time.time)
    kind: str = "page"                      # page | history | downloads | bookmarks | saved | home | error
    req_url: str = ""                       # the URL that was requested (before redirects)
    truncated: bool = False                 # cut by the byte budget or a dropped connection
    forms: list = field(default_factory=list)
    meta: list = field(default_factory=list)  # per-link payload for internal pages
    css_theme: dict = field(default_factory=dict)  # CSS-derived terminal styles for this document
    feeds: list = field(default_factory=list)       # discovered RSS / Atom feed URLs


class Stats:
    def __init__(self) -> None:
        self.wire = self.raw = self.hits = self.reqs = 0
        self.lock = threading.Lock()

    def add(self, wire: int = 0, raw: int = 0, hit: bool = False) -> None:
        with self.lock:
            self.reqs += 1
            self.wire += wire
            self.raw += raw
            self.hits += 1 if hit else 0


STATS = Stats()


def fmt_bytes(n: int) -> str:
    return f"{n}B" if n < 1024 else f"{n / 1024:.1f}K" if n < 1 << 20 else f"{n / (1 << 20):.1f}M"


# ───────────────────────────── url helpers ─────────────────────────────

TRACKING = re.compile(r"^(utm_|fbclid$|gclid$|mc_eid$|mc_cid$|igshid$|ref_src$|_hsenc$|_hsmi$)")


def safe_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Only HTTP and HTTPS addresses are supported.")
    return url


def clean_url(url: str) -> str:
    """Drop fragments and tracking parameters; unwrap DuckDuckGo redirects (saves a hop)."""
    p = urlsplit(url)
    if p.hostname and p.hostname.endswith("duckduckgo.com") and p.path.startswith("/l/"):
        real = parse_qs(p.query).get("uddg", [None])[0]
        if real:
            return clean_url(unquote(real))
    if p.query:
        kept = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING.match(k)]
        p = p._replace(query=urlencode(kept))
    return urlunsplit(p._replace(fragment=""))


def wire_url(url: str) -> str:
    """Make a URL safe to put on the wire (IDNA host, percent-encoded path/query)."""
    p = urlsplit(url)
    host = p.hostname or ""
    try:
        host = host.encode("idna").decode()
    except UnicodeError:
        pass
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{p.port}" if p.port else "")
    return urlunsplit((p.scheme, netloc, quote(p.path or "/", safe="/%:@!$&'()*+,;=~-._"),
                       quote(p.query, safe="=&%+/:?@!$'()*,;~-._"), ""))


def search_url(query: str, template: str = "") -> str:
    return (template or CONFIG["search_default"] or SEARCH_URL + "%s").replace("%s", quote_plus(query))


def normalize_input(value: str) -> tuple[str, bool]:
    """Turn address-bar text into (url, is_search). Understands search shortcuts like "w cats"."""
    value = value.strip()
    if not value:
        raise ValueError("Enter an address or a search query.")
    if value.startswith("?"):
        query = value[1:].strip()
        if not query:
            raise ValueError("Enter a search query after '?'.")
        return search_url(query), True
    m = re.match(r"^([\w-]+)\s+(.+)$", value)
    if m and m.group(1) in CONFIG["search_engines"]:
        return search_url(m.group(2).strip(), CONFIG["search_engines"][m.group(1)]), True
    if value.lower().startswith(("http://", "https://")):
        return safe_url(value), False
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", value) and not re.match(r"^[a-zA-Z0-9.-]+:\d+(?:/|$)", value):
        raise ValueError("Only HTTP and HTTPS addresses are supported.")
    if any(ch.isspace() for ch in value):
        return search_url(value), True
    host = value.split("/", 1)[0]
    if re.match(r"^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$", host):
        return safe_url("http://" + value), False
    if "." in host:
        return safe_url("https://" + value), False
    return search_url(value), True


# ───────────────────────────── network + cache ─────────────────────────────

_SSL_CTX = None


def _ssl_ctx() -> ssl.SSLContext:
    global _SSL_CTX
    if _SSL_CTX is None:
        _SSL_CTX = ssl.create_default_context()
    return _SSL_CTX


class Pool:
    """Keep-alive connections: a second page on the same host skips DNS + TLS."""
    IDLE_SECONDS = 25

    def __init__(self) -> None:
        self.idle: dict = {}
        self.lock = threading.Lock()

    def take(self, key: tuple):
        now = time.time()
        with self.lock:
            lst = self.idle.get(key, [])
            while lst:
                conn, stamp = lst.pop()
                if now - stamp < self.IDLE_SECONDS:
                    return conn
                conn.close()
        return None

    def give(self, key: tuple, conn) -> None:
        with self.lock:
            lst = self.idle.setdefault(key, [])
            if len(lst) >= 2:
                conn.close()
            else:
                lst.append((conn, time.time()))

    @staticmethod
    def make(scheme: str, host: str, port: int):
        if scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=TIMEOUT, context=_ssl_ctx())
        return http.client.HTTPConnection(host, port, timeout=TIMEOUT)


POOL = Pool()


def _use_proxy(url: str) -> bool:
    proxies = getproxies()
    p = urlparse(url)
    return bool(proxies.get(p.scheme)) and not proxy_bypass(p.hostname or "")


class Response:
    """Uniform wrapper over http.client / urllib responses."""
    def __init__(self, resp, conn, key, url: str):
        self.resp, self.conn, self.key, self.url = resp, conn, key, url
        self.req_bytes = 0
        self.status = getattr(resp, "status", None) or getattr(resp, "code", 200)
        self.reason = getattr(resp, "reason", "") or ""
        self.headers = resp.headers

    def read(self, n: int) -> bytes:
        return self.resp.read(n)

    def close(self, reusable: bool = False) -> None:
        try:
            if self.conn is not None:
                if reusable and not getattr(self.resp, "will_close", True):
                    POOL.give(self.key, self.conn)
                    return
                self.conn.close()
            else:
                self.resp.close()
        except Exception:
            pass


JAR = http.cookiejar.LWPCookieJar()
_jar_state = {"dirty": False, "saved": 0.0}


def cookies_path() -> Path:
    return DATA_DIR / "cookies.lwp"


def cookies_load() -> None:
    JAR.clear()
    try:
        JAR.load(str(cookies_path()), ignore_discard=False, ignore_expires=False)
    except (OSError, http.cookiejar.LoadError):
        pass


def cookies_save(force: bool = False) -> None:
    """Persist non-session cookies (0600). Session cookies never touch the disk."""
    if CONFIG["cookies"] != "persistent" or not (force or _jar_state["dirty"]):
        return
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = cookies_path()
        JAR.save(str(path), ignore_discard=False)
        os.chmod(path, 0o600)
        _jar_state["dirty"], _jar_state["saved"] = False, time.time()
    except OSError:
        pass


def cookies_clear() -> int:
    n = len(JAR)
    JAR.clear()
    _jar_state["dirty"] = True
    cookies_save(force=True)
    return n


class _Info:
    """Adapter: cookiejar wants response.info()."""
    def __init__(self, headers):
        self.headers = headers

    def info(self):
        return self.headers


def _request_bytes(url: str, headers: dict, method: str = "GET", body: Optional[bytes] = None) -> int:
    p = urlsplit(url)
    line = len(method) + len("  HTTP/1.1\r\n") + len(p.path or "/") + (len(p.query) + 1 if p.query else 0)
    return (line + sum(len(k) + len(v) + 4 for k, v in headers.items()) + len("Host: \r\n") + len(p.netloc) + 2
            + (len(body) if body else 0))


def http_request(method: str, url: str, headers: dict, body: Optional[bytes] = None,
                 use_cookies: Optional[bool] = None) -> Response:
    """HTTP with redirects and cookies. Uses pooled keep-alive connections unless a proxy is configured.

    A POST that is redirected with 301/302/303 becomes a GET, as browsers do."""
    spent = 0
    use_cookies = (CONFIG["cookies"] != "off") if use_cookies is None else use_cookies
    for _ in range(MAX_REDIRECTS + 1):
        safe_url(url)
        hdrs = dict(headers)
        creq = None
        if use_cookies:
            creq = Request(url)
            JAR.add_cookie_header(creq)
            cookie = creq.get_header("Cookie")
            if cookie:
                hdrs["Cookie"] = cookie
        spent += _request_bytes(url, hdrs, method, body)
        if _use_proxy(url):
            try:
                resp = urlopen(Request(url, data=body, headers=hdrs, method=method), timeout=TIMEOUT)
            except HTTPError as exc:
                resp = exc
            if creq is not None:
                JAR.extract_cookies(_Info(resp.headers), creq)
                _jar_state["dirty"] = True
            out = Response(resp, None, None, resp.geturl())
            out.req_bytes = spent
            return out
        p = urlsplit(url)
        port = p.port or (443 if p.scheme == "https" else 80)
        key = (p.scheme, p.hostname, port)
        path = (p.path or "/") + ("?" + p.query if p.query else "")
        resp = conn = None
        for attempt in (0, 1):
            conn = POOL.take(key) if attempt == 0 else None
            reused = conn is not None
            if conn is None:
                conn = POOL.make(p.scheme, p.hostname, port)
            try:
                conn.request(method, path, body=body, headers=hdrs)
                resp = conn.getresponse()
                break
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError,
                    http.client.CannotSendRequest, http.client.ResponseNotReady):
                conn.close()
                if not reused or method != "GET":          # never silently replay a POST
                    raise
            except Exception:
                conn.close()
                raise
        if resp is None:
            raise RuntimeError("Connection dropped")
        if creq is not None and resp.msg.get_all("Set-Cookie"):
            JAR.extract_cookies(_Info(resp.msg), creq)
            _jar_state["dirty"] = True
        location = resp.getheader("Location")
        if resp.status in (301, 302, 303, 307, 308) and location:
            try:
                resp.read(4096)
            except Exception:
                pass
            wrapped = Response(resp, conn, key, url)
            wrapped.close(reusable=False)
            url = wire_url(clean_url_keep_query(urljoin(url, location)))
            if resp.status in (301, 302, 303) and method == "POST":
                method, body = "GET", None
                headers = {k: v for k, v in headers.items() if k.lower() not in ("content-type", "content-length")}
            continue
        out = Response(resp, conn, key, url)
        out.req_bytes = spent
        return out
    raise RuntimeError("Too many redirects")


def http_get(url: str, headers: dict) -> Response:
    return http_request("GET", url, headers)


def clean_url_keep_query(url: str) -> str:
    return urlunsplit(urlsplit(url)._replace(fragment=""))


def read_body(resp: Response, encoding: str, budget: Optional[int] = None) -> tuple[bytes, int, bool]:
    """Stream the body with wire and decoded caps. Returns (decoded, wire_bytes, truncated).

    A connection that drops mid-page yields what arrived so far (truncated=True), not an error."""
    limit = budget or CONFIG["budget"]
    decoder = zlib.decompressobj(32 + zlib.MAX_WBITS) if encoding in ("gzip", "x-gzip", "deflate") else None
    if encoding not in ("", "identity", "gzip", "x-gzip", "deflate"):
        raise RuntimeError(f"Unsupported compression: {encoding}")
    out = bytearray()
    wire = 0
    truncated = False
    broken = False
    while True:
        try:
            chunk = resp.read(16384)
        except http.client.IncompleteRead as exc:
            chunk, broken = exc.partial, True
        except (OSError, http.client.HTTPException):
            chunk, broken = b"", True
        if not chunk and not broken:
            break
        wire += len(chunk)
        if decoder is None:
            room = MAX_DECODED_BYTES - len(out)
            out += chunk[:room]
            truncated = len(chunk) > room
        else:
            data = chunk
            try:
                while data:
                    room = MAX_DECODED_BYTES - len(out)
                    if room <= 0:
                        truncated = True
                        break
                    out += decoder.decompress(data, room)
                    data = decoder.unconsumed_tail
                    if decoder.eof:
                        break
            except zlib.error:
                if not out and encoding == "deflate":   # raw deflate without zlib header
                    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
                    try:
                        out += decoder.decompress(chunk, MAX_DECODED_BYTES)
                    except zlib.error as exc:
                        raise RuntimeError(f"Could not decompress page: {exc}") from exc
                else:
                    truncated = True
                    break
        if truncated or broken or wire >= limit:
            truncated = True
            break
    if not truncated:                                      # http.client reports a short body as a clean EOF
        declared = resp.headers.get("Content-Length")
        if declared and declared.isdigit() and wire < int(declared):
            truncated = True
    return bytes(out), wire, truncated


def _cache_paths(url: str) -> tuple[Path, Path]:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return CACHE_DIR / (digest + ".json"), CACHE_DIR / (digest + ".z")


def cache_load(url: str):
    meta_path, body_path = _cache_paths(url)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return meta, zlib.decompress(body_path.read_bytes())
    except (OSError, ValueError, zlib.error):
        return None, None


def cache_store(url: str, meta: dict, body: bytes) -> None:
    meta_path, body_path = _cache_paths(url)
    try:
        old = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        if old.get("pinned"):                              # a refresh must not un-save a saved page
            meta.update(pinned=True, title=old.get("title", ""), pinned_at=old.get("pinned_at", time.time()))
    except (OSError, ValueError):
        pass
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        body_path.write_bytes(zlib.compress(body, 6))
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    except OSError:
        pass


def cache_pin(url: str, title: str = "") -> bool:
    """Mark a cached page as saved: it survives pruning and is readable offline. Costs zero bytes."""
    meta_path, _ = _cache_paths(url)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.update(pinned=True, title=title or meta.get("title", ""), pinned_at=time.time())
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        return True
    except (OSError, ValueError):
        return False


def cache_unpin(url: str) -> None:
    meta_path, _ = _cache_paths(url)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("pinned", None)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    except (OSError, ValueError):
        pass


def cache_pinned() -> list:
    out = []
    try:
        for mp in CACHE_DIR.glob("*.json"):
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if meta.get("pinned"):
                bp = mp.with_suffix(".z")
                out.append({"url": meta.get("final_url", ""), "title": meta.get("title", ""),
                            "at": meta.get("pinned_at", 0), "size": bp.stat().st_size if bp.exists() else 0})
    except OSError:
        pass
    out.sort(key=lambda e: -e["at"])
    seen, uniq = set(), []
    for e in out:                                          # a page is cached under its requested and final URL
        if e["url"] not in seen:
            seen.add(e["url"]); uniq.append(e)
    return uniq


def cache_prune() -> None:
    """Keep the cache bounded: oldest-used entries go first."""
    try:
        entries = []
        for meta in CACHE_DIR.glob("*.json"):
            try:
                if json.loads(meta.read_text(encoding="utf-8")).get("pinned"):
                    continue                               # saved pages are never pruned
            except (OSError, ValueError):
                pass
            body = meta.with_suffix(".z")
            size = meta.stat().st_size + (body.stat().st_size if body.exists() else 0)
            entries.append((meta.stat().st_mtime, size, meta, body))
        total = sum(e[1] for e in entries)
        if len(entries) <= CACHE_MAX_FILES and total <= CACHE_MAX_BYTES:
            return
        entries.sort(key=lambda e: e[0])
        while entries and (len(entries) > CACHE_MAX_FILES * 0.8 or total > CACHE_MAX_BYTES * 0.8):
            _, size, meta, body = entries.pop(0)
            total -= size
            for path in (meta, body):
                try:
                    path.unlink()
                except OSError:
                    pass
    except OSError:
        pass


class NotText(RuntimeError):
    """The server answered with something that is not text (a file to download)."""
    def __init__(self, ctype: str, size: str, url: str):
        super().__init__(f"Not text: {ctype}")
        self.ctype, self.size, self.url = ctype, size, url


def _readable(ctype: str) -> bool:
    return (ctype.startswith("text/") or ctype in ("application/xhtml+xml", "application/xml", "application/json")
            or ctype.endswith("+json") or ctype.endswith("+xml"))


def _get_with_retry(url: str, headers: dict, method: str = "GET", body: Optional[bytes] = None) -> "Response":
    """http_request with backoff on connection-level failures (GET only), and readable error messages."""
    delay, retries = 0.6, (CONFIG["retries"] if method == "GET" else 0)
    for attempt in range(retries + 1):
        try:
            return http_request(method, url, headers, body)
        except ssl.SSLError as exc:                        # certificate/protocol problems won't fix themselves
            raise RuntimeError(f"TLS error: {exc}") from exc
        except socket.timeout as exc:
            err = RuntimeError("Connection timed out")
            err.__cause__ = exc
        except URLError as exc:
            err = RuntimeError(f"Connection failed: {exc.reason}")
            err.__cause__ = exc
        except (OSError, http.client.HTTPException) as exc:
            err = RuntimeError(f"Connection failed: {exc}")
            err.__cause__ = exc
        if attempt == retries:
            raise err
        time.sleep(delay)
        delay *= 2.5
    raise RuntimeError("unreachable")




def _fetch_page_css(raw: bytes, final_url: str) -> tuple[str, int]:
    """Fetch a small, bounded set of CSS stylesheets; failures never block page reading."""
    try:
        html = _decode(raw, "utf-8")
        inline, urls = cssmod.collect_sources(html, final_url)
    except Exception:
        return "", 0
    parts = [inline] if inline else []
    total, wire_total = len(inline.encode("utf-8", "replace")), 0
    headers = {"User-Agent": CONFIG.get("user_agent") or USER_AGENT,
               "Accept": "text/css,text/plain;q=0.8,*/*;q=0.1",
               "Accept-Language": CONFIG.get("accept_language") or "en",
               "Accept-Encoding": "gzip, deflate", "Save-Data": "on"}
    for target in urls[:cssmod.MAX_STYLESHEETS]:
        if total >= cssmod.MAX_CSS_BYTES:
            break
        try:
            resp = _get_with_retry(wire_url(target), headers)
            overhead = len(str(resp.headers)) + resp.req_bytes
            try:
                ctype = resp.headers.get_content_type()
                if ctype not in ("text/css", "text/plain", "application/octet-stream"):
                    resp.close(reusable=False)
                    continue
                encoding = (resp.headers.get("Content-Encoding") or "identity").lower()
                budget = min(cssmod.MAX_CSS_FILE_BYTES, cssmod.MAX_CSS_BYTES - total)
                body, wire, truncated = read_body(resp, encoding, budget)
                resp.close(reusable=not truncated)
                spent = wire + overhead
                wire_total += spent
                STATS.add(wire=spent, raw=len(body))
                if body:
                    decoded = _decode(body, resp.headers.get_content_charset() or "utf-8")
                    parts.append(decoded)
                    total += len(body)
            except Exception:
                resp.close(reusable=False)
                raise
        except Exception:
            # A blocked CDN or a transient stylesheet error must not make the HTML unusable.
            continue
    return "\n".join(parts)[:cssmod.MAX_CSS_BYTES], wire_total


def fetch_document(url: str, force: bool = False, on_binary=None, budget: Optional[int] = None,
                   method: str = "GET", data: Optional[bytes] = None, content_type: str = "") -> Document:
    """Fetch one page, spending as few bytes as possible.

    Order of preference: fresh cache (0 bytes) → conditional request (~300 bytes if unchanged) →
    download within the byte budget. Offline mode and a failing network fall back to the cached copy."""
    started = time.time()
    safe_url(url)
    post = method == "POST"
    use_cache = CONFIG["page_cache"] and not post
    meta, cached = cache_load(url) if use_cache else (None, None)
    now = time.time()
    have = bool(meta) and cached is not None

    def ms() -> int:
        return int((time.time() - started) * 1000)

    def from_cache(source: str, status: str) -> Document:
        css_text = meta.get("css_text", "")
        css_wire = 0
        if (CONFIG.get("reader_css") and not meta.get("css_loaded") and not CONFIG.get("offline")
                and meta.get("content_type") in ("text/html", "application/xhtml+xml")):
            css_text, css_wire = _fetch_page_css(cached, meta.get("final_url", url))
            meta["css_text"], meta["css_loaded"] = css_text, True
            cache_store(url, meta, cached)
        STATS.add(raw=len(cached), hit=True, wire=css_wire)
        doc = _document_from_bytes(meta["final_url"], cached, meta["content_type"], meta["charset"], status, False,
                                    css_text)
        doc.source, doc.wire, doc.ms, doc.req_url = source, css_wire, ms(), url
        return doc

    if have and not force and now < meta.get("fresh_until", 0):
        return from_cache("cache", "CACHED")
    if CONFIG["offline"]:
        if post:
            raise RuntimeError("Offline mode — forms can't be submitted. Press M-o to go back online.")
        if have:
            return from_cache("offline", "OFFLINE (saved copy)")
        raise RuntimeError("Offline mode — this page isn't saved on this device.\n"
                           "Press M-o to go back online, or save pages ahead of time (M-s, M-a, ryoser --save).")

    headers = {
        "User-Agent": CONFIG["user_agent"] or USER_AGENT,
        "Accept": "text/html,text/plain;q=0.9,application/json;q=0.8,*/*;q=0.1",
        "Accept-Language": CONFIG["accept_language"] or "en",
        "Accept-Encoding": "gzip, deflate",
        "Save-Data": "on",
    }
    if post:
        headers["Content-Type"] = content_type or "application/x-www-form-urlencoded"
    if have:
        if meta.get("etag"):
            headers["If-None-Match"] = meta["etag"]
        if meta.get("last_modified"):
            headers["If-Modified-Since"] = meta["last_modified"]

    target = wire_url(url)
    try:
        resp = _get_with_retry(target, headers, method, data)
    except RuntimeError as exc:
        if have and not post:                                           # network down: a stale copy beats an error page
            doc = from_cache("stale", f"STALE — {exc}")
            return doc
        raise
    overhead = len(str(resp.headers)) + resp.req_bytes
    try:
        if resp.status == 304 and have:
            resp.close(reusable=True)
            meta["fresh_until"] = now + min(meta.get("max_age", 0), CACHE_MAX_FRESH)
            cache_store(url, meta, cached)
            css_text = meta.get("css_text", "")
            css_wire = 0
            if (CONFIG.get("reader_css") and not meta.get("css_loaded") and
                    meta.get("content_type") in ("text/html", "application/xhtml+xml")):
                css_text, css_wire = _fetch_page_css(cached, meta.get("final_url", url))
                meta["css_text"], meta["css_loaded"] = css_text, True
                cache_store(url, meta, cached)
            STATS.add(wire=overhead + css_wire, raw=len(cached), hit=True)
            doc = _document_from_bytes(meta["final_url"], cached, meta["content_type"], meta["charset"],
                                       "304 NOT MODIFIED", False, css_text)
            doc.source, doc.wire, doc.ms, doc.req_url = "304", overhead + css_wire, ms(), url
            return doc

        ctype = resp.headers.get_content_type()
        if not _readable(ctype):                          # decided from the headers: no body bytes read here
            size = resp.headers.get("Content-Length") or ""
            if on_binary is not None:
                STATS.add(wire=overhead)
                return on_binary(resp, ctype)             # the callee now owns (and closes) the response
            resp.close(reusable=False)
            STATS.add(wire=overhead)
            raise NotText(ctype, size, resp.url)
        charset = resp.headers.get_content_charset() or ""
        encoding = (resp.headers.get("Content-Encoding") or "identity").lower()
        body, wire, truncated = read_body(resp, encoding, budget)
        resp.close(reusable=not truncated)
    except Exception:
        resp.close(reusable=False)
        raise

    status = f"{resp.status} {resp.reason}".strip()
    css_text, css_wire = "", 0
    if CONFIG.get("reader_css") and ctype in ("text/html", "application/xhtml+xml") and not truncated:
        css_text, css_wire = _fetch_page_css(body, resp.url)
    STATS.add(wire=wire + overhead, raw=len(body))
    cc = (resp.headers.get("Cache-Control") or "").lower()
    max_age = 0
    if "no-store" not in cc and "no-cache" not in cc:
        m = re.search(r"max-age=(\d+)", cc)
        max_age = min(int(m.group(1)), CACHE_MAX_FRESH) if m else 0
    if use_cache and resp.status == 200 and not truncated and "no-store" not in cc:
        entry = {"final_url": resp.url, "content_type": ctype, "charset": charset,
                 "etag": resp.headers.get("ETag"), "last_modified": resp.headers.get("Last-Modified"),
                 "max_age": max_age, "fresh_until": now + max_age,
                 "css_text": css_text, "css_loaded": bool(CONFIG.get("reader_css"))}
        cache_store(url, dict(entry), body)
        if resp.url != url:                                # also reachable by its final address (back, saved pages)
            cache_store(resp.url, dict(entry), body)
    doc = _document_from_bytes(resp.url, body, ctype, charset, status, truncated, css_text)
    doc.source, doc.wire, doc.ms, doc.req_url = "net", wire + overhead + css_wire, ms(), url
    return doc


# ───────────────────────────── HTML → blocks ─────────────────────────────

SKIP = {"script", "style", "noscript", "svg", "canvas", "template", "iframe", "object"}
FLOW = {"div", "section", "header", "footer", "main", "nav", "aside", "article", "form", "figcaption", "tr",
        "dt", "dd", "address", "details", "summary", "fieldset", "center", "li", "body"}
SPACED = {"p", "table", "dl", "figure"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
ZONE_TAGS = {"nav", "aside", "header", "footer", "main", "article"}
BOILER = {"nav", "aside", "header", "footer"}
MAINS = {"main", "article"}


class PageParser(HTMLParser):
    """Turns HTML into styled blocks. It never executes anything."""

    def __init__(self, base_url: str, css_rules: Optional[list] = None, adblock_enabled: bool = True):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.css_rules = css_rules or []
        self.adblock_enabled = adblock_enabled
        self.adblock_domains = tuple(CONFIG.get("adblock_domains", ()) or ())
        self.adblock_keywords = tuple(CONFIG.get("adblock_keywords", ()) or ())
        self.css_theme = cssmod.build_terminal_theme(self.css_rules)
        self.feeds: list[dict] = []
        self.tagstack: list[tuple[str, dict]] = []
        self.css_stack: list[tuple[str, int]] = []
        self.box_stack: list[str] = []
        # Keep every non-void element so nested boxes close at the matching tag,
        # even when the same tag appears deeper in malformed/real-world HTML.
        self.element_stack: list[tuple[str, bool]] = []
        self.blocks: list[Block] = []
        self.runs: list[Run] = []
        self.links: list[Link] = []
        self.link_map: dict[str, int] = {}
        self.title = ""
        self.h1 = ""
        self.in_title = False
        self.skip = self.bold = self.head = self.pre = self.code = self.indent = 0
        self.lists: list[list] = []
        self.zstack: list[tuple[str, str]] = []
        self.forms: list = []
        self.cur_form = None
        self.cur_field = None
        self.cur_opt = None
        self.capture = None
        self.in_select = False
        self.link: Optional[int] = None
        self.link_text = ""
        self.prefix = ""
        self.pfx_indent = 0
        self.spaced = False

    def _style(self) -> int:
        if self.link is not None:
            return CSS_LINK if any(style == CSS_LINK for _tag, style in self.css_stack) else A
        if self.css_stack:
            return self.css_stack[-1][1]
        if self.head:
            return H
        if self.pre or self.code:
            return C
        return B if self.bold else N

    def _zone(self) -> int:
        zone = 0
        for _, name in self.zstack:
            if name in BOILER:
                zone |= 1
            if name in MAINS:
                zone |= 2
        return zone

    def flush(self) -> None:
        runs, self.runs = self.runs, []
        chars = "\n" if self.pre else None
        while runs and not runs[0].text.strip(chars):
            runs.pop(0)
        while runs and not runs[-1].text.strip(chars):
            runs.pop()
        if runs:
            runs[0] = runs[0]._replace(text=runs[0].text.lstrip(chars))
            runs[-1] = runs[-1]._replace(text=runs[-1].text.rstrip(chars))
            indent = self.pfx_indent if self.prefix else self.indent
            self.blocks.append(Block("pre" if self.pre else "p", self.spaced, indent, self.prefix, runs, self._zone()))
            self.spaced = False
        self.prefix = ""

    def gap(self) -> None:
        self.flush()
        self.spaced = True

    def _apply_inline_theme(self, tag: str, attrs: dict, decl: dict) -> None:
        """Carry inline or class-matched CSS into the page's semantic terminal palette."""
        classes = set((attrs.get("class") or "").split())
        if tag == "body":
            role = "site_text"
        elif tag in HEADINGS:
            role = "site_heading"
        elif tag == "a":
            role = "site_link"
        elif tag in ("pre", "code", "kbd", "samp"):
            role = "site_code"
        elif tag == "small" or classes.intersection({"muted", "secondary", "text-muted"}):
            role = "site_muted"
        elif cssmod.element_has_box(tag, decl, 0):
            role = "site_panel"
        else:
            role = "site_text" if decl.get("color") else None
        if role:
            old = self.css_theme.get(role, (None, None, ""))
            fg = cssmod.color(decl.get("color", "")) or old[0]
            bg = cssmod._bg(decl) or old[1]
            flags = set(x for x in old[2].split(";") if x)
            weight = decl.get("font-weight", "").lower()
            if weight in ("bold", "600", "700", "800", "900"):
                flags.add("1")
            elif weight in ("normal", "400"):
                flags.discard("1")
            if decl.get("font-style", "").lower() == "italic":
                flags.add("3")
            decoration = decl.get("text-decoration", "").lower()
            if decoration.startswith("underline"):
                flags.add("4")
            self.css_theme[role] = (fg, bg, ";".join(sorted(flags)))
        if cssmod.element_has_box(tag, decl, 0):
            edge = cssmod.border_color(decl)
            if edge:
                self.css_theme["site_border"] = (edge, None, "")

    def _add_field(self, f: Field) -> None:
        form = self.cur_form
        if form is None:
            return
        form.fields.append(f)
        if f.kind == "hidden" or len(self.links) >= 2000:
            return
        self.links.append(Link(f.name or f.kind, "", field=(len(self.forms) - 1, len(form.fields) - 1)))
        self.runs.append(Run(field_text(f), F, len(self.links) - 1))

    def _finish_option(self) -> None:
        opt, f = self.cur_opt, self.cur_field
        if opt is None or f is None:
            return
        label = " ".join("".join(self.capture or []).split())
        value = opt[0] if opt[0] is not None else label
        f.options.append((value, label))
        if opt[1]:                                  # an explicit `selected`
            f.value, f.checked = value, True        # (checked doubles as "selection seen" while parsing)
        self.cur_opt, self.capture = None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        tag = tag.lower()
        void = tag in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
        if self.skip:
            if not void:
                self.skip += 1
            return
        if tag == "title":
            self.in_title = True
            return
        if tag in SKIP:
            self.skip = 1
            return
        ancestry = self.tagstack + [(tag, a)]
        decl = cssmod.resolve(ancestry, self.css_rules, a.get("style", "")) if self.css_rules else cssmod.parse_declarations(a.get("style", ""))
        if (self.adblock_enabled and adblock.ad_element(tag, a, self.adblock_keywords)) or cssmod.element_hidden(decl):
            if not void:
                self.skip = 1
            return
        if self.adblock_enabled and tag == "a":
            href = (a.get("href") or "").strip()
            if href and adblock.blocked_url(urljoin(self.base_url, href), self.adblock_domains):
                self.skip = 1
                return
        if tag == "link":
            rel = set((a.get("rel") or "").lower().split())
            typ = (a.get("type") or "").lower()
            href = (a.get("href") or "").strip()
            if "alternate" in rel and ("rss" in typ or "atom" in typ or "xml" in typ) and href:
                target = urljoin(self.base_url, href)
                parsed = urlparse(target)
                if parsed.scheme in ("http", "https") and parsed.netloc and target not in [f["url"] for f in self.feeds]:
                    self.feeds.append({"url": target, "title": a.get("title") or ""})
        self._apply_inline_theme(tag, a, decl)
        style_id = cssmod.role_style(tag, decl, a)
        if style_id is not None and not void:
            self.css_stack.append((tag, style_id))
        is_box = cssmod.element_has_box(tag, decl, len(self.box_stack))
        if is_box:
            self.flush()
            box_zone = self._zone() | (2 if tag in MAINS else 0) | (1 if tag in BOILER else 0)
            self.blocks.append(Block("box-start", True, 0, "", [], box_zone))
            self.box_stack.append(tag)
        if not void:
            self.tagstack.append((tag, a))
            self.element_stack.append((tag, is_box))
        if tag in ZONE_TAGS:
            self.flush()
            in_main = any(n in MAINS for _, n in self.zstack)
            name = tag if (tag in MAINS or tag == "nav" or tag == "aside" or not in_main) else "n"
            self.zstack.append((tag, name))
        if tag == "form":
            self.flush()
            self.cur_form = Form(urljoin(self.base_url, a.get("action") or "") if a.get("action") else "",
                                 (a.get("method") or "get").lower(), (a.get("enctype") or "").lower())
            self.forms.append(self.cur_form)
            return
        if tag == "input" and self.cur_form is not None:
            t = (a.get("type") or "text").lower()
            name = a.get("name") or ""
            if t == "hidden":
                self._add_field(Field("hidden", name, a.get("value") or ""))
            elif t in ("checkbox", "radio"):
                self._add_field(Field(t, name, a.get("value") or "on", checked="checked" in a))
            elif t in ("submit", "image"):
                label = a.get("value") or a.get("alt") or "Submit"
                self._add_field(Field("submit", name, a.get("value") or "", label))
            elif t in ("button", "reset", "file"):
                pass
            else:
                self._add_field(Field("password" if t == "password" else "text", name, a.get("value") or "",
                                      placeholder=a.get("placeholder") or ""))
            return
        if tag == "textarea" and self.cur_form is not None:
            self.cur_field, self.capture = Field("textarea", a.get("name") or "", placeholder=a.get("placeholder") or ""), []
            return
        if tag == "select" and self.cur_form is not None:
            self.cur_field, self.in_select, self.capture, self.cur_opt = Field("select", a.get("name") or ""), True, None, None
            return
        if tag == "option" and self.in_select:
            self._finish_option()
            self.cur_opt, self.capture = (a.get("value"), "selected" in a), []
            return
        if tag == "button" and self.cur_form is not None and (a.get("type") or "submit").lower() == "submit":
            self.cur_field, self.capture = Field("submit", a.get("name") or "", a.get("value") or ""), []
            return
        if tag in HEADINGS:
            self.gap()
            self.head += 1
            self.runs.append(Run("§ " if tag in ("h1", "h2") else "› ", H, None))
        elif tag in ("ul", "ol"):
            self.flush() if self.lists else self.gap()
            self.lists.append([tag, 0])
            self.indent += 2
        elif tag == "li":
            self.flush()
            ent = self.lists[-1] if self.lists else ["ul", 0]
            if ent[0] == "ol":
                ent[1] += 1
                self.prefix = f"{ent[1]}. "
            else:
                self.prefix = "· "
            self.pfx_indent = max(0, self.indent - 2)
        elif tag == "blockquote":
            self.gap()
            self.indent += 2
        elif tag == "pre":
            self.gap()
            self.pre += 1
        elif tag in SPACED:
            self.gap()
        elif tag in FLOW:
            self.flush()
        elif tag == "br":
            self.runs.append(Run("\n", N, None))
        elif tag == "hr":
            self.gap()
            self.blocks.append(Block("hr", True, 0, "", [], self._zone()))
            self.spaced = True
        elif tag in ("td", "th"):
            if self.runs:
                self.runs.append(Run(" │ ", D, None))
            if tag == "th":
                self.bold += 1
        elif tag in ("b", "strong", "em", "i"):
            self.bold += 1
        elif tag in ("code", "kbd", "tt", "samp"):
            self.code += 1
        elif tag == "img":
            alt = (a.get("alt") or "").strip()
            if alt and len(alt) < 80:
                self.runs.append(Run(f"[image: {alt}]", D, self.link))
                if self.link is not None:
                    self.link_text += alt
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href and not href.startswith("#") and not href.lower().startswith(("javascript:", "mailto:", "tel:", "data:")):
                target = clean_url(urljoin(self.base_url, href))
                if (urlparse(target).scheme in ("http", "https") and urlparse(target).netloc and len(self.links) < 2000
                        and not (self.adblock_enabled and adblock.blocked_url(target, self.adblock_domains))):
                    if target not in self.link_map:
                        self.link_map[target] = len(self.links)
                        self.links.append(Link("", target))
                    self.link = self.link_map[target]
                    self.link_text = ""

    def _unwind_tag(self, tag: str) -> None:
        # HTML is frequently imperfect. Closing a parent also closes its open
        # descendants, mirroring browser parser recovery closely enough for boxes.
        match = next((i for i in range(len(self.element_stack) - 1, -1, -1)
                      if self.element_stack[i][0] == tag), None)
        if match is not None:
            closing = self.element_stack[match:]
            del self.element_stack[match:]
            for name, is_box in reversed(closing):
                if is_box:
                    self.flush()
                    self.blocks.append(Block("box-end", True, 0, "", [], self._zone()))
                    for i in range(len(self.box_stack) - 1, -1, -1):
                        if self.box_stack[i] == name:
                            del self.box_stack[i]
                            break
        for i in range(len(self.css_stack) - 1, -1, -1):
            if self.css_stack[i][0] == tag:
                del self.css_stack[i:]
                break
        for i in range(len(self.tagstack) - 1, -1, -1):
            if self.tagstack[i][0] == tag:
                del self.tagstack[i:]
                break

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.skip:
            self.skip = max(0, self.skip - 1)
            return
        if tag == "title":
            self.in_title = False
            return
        if tag in SKIP:
            return
        if tag == "form":
            self.flush()
            self.cur_form = None
            self._unwind_tag(tag)
            return
        if tag == "textarea" and self.cur_field is not None and self.cur_field.kind == "textarea":
            f, self.cur_field = self.cur_field, None
            f.value = "".join(self.capture or []).lstrip("\n")
            self.capture = None
            self._add_field(f)
            self._unwind_tag(tag)
            return
        if tag == "option" and self.in_select:
            self._finish_option()
            self._unwind_tag(tag)
            return
        if tag == "select" and self.in_select:
            self._finish_option()
            f, self.cur_field, self.in_select = self.cur_field, None, False
            if not f.checked and f.options:
                f.value = f.options[0][0]
            f.checked = False
            self._add_field(f)
            self._unwind_tag(tag)
            return
        if tag == "button" and self.cur_field is not None and self.cur_field.kind == "submit":
            f, self.cur_field = self.cur_field, None
            f.label = " ".join("".join(self.capture or []).split()) or f.value or "Submit"
            self.capture = None
            self._add_field(f)
            self._unwind_tag(tag)
            return
        self._unwind_tag(tag)
        if tag in ZONE_TAGS:
            self.flush()
            for i in range(len(self.zstack) - 1, -1, -1):
                if self.zstack[i][0] == tag:
                    del self.zstack[i:]
                    break
        if tag in HEADINGS:
            if tag == "h1" and not self.h1:
                self.h1 = "".join(r.text for r in self.runs[1:]).strip()
            self.gap()
            self.head = max(0, self.head - 1)
        elif tag in ("ul", "ol"):
            self.flush()
            if self.lists:
                self.lists.pop()
                self.indent = max(0, self.indent - 2)
            if not self.lists:
                self.spaced = True
        elif tag == "blockquote":
            self.gap()
            self.indent = max(0, self.indent - 2)
        elif tag == "pre":
            self.gap()
            self.pre = max(0, self.pre - 1)
        elif tag in SPACED:
            self.gap()
        elif tag in FLOW:
            self.flush()
        elif tag in ("th", "b", "strong", "em", "i"):
            self.bold = max(0, self.bold - 1)
        elif tag in ("code", "kbd", "tt", "samp"):
            self.code = max(0, self.code - 1)
        elif tag == "a" and self.link is not None:
            idx, self.link = self.link, None
            label = self.link_text.strip()
            if label and not self.links[idx].label:
                self.links[idx].label = label
            self.runs.append(Run(f"[{idx + 1}]" if label else f"↗[{idx + 1}]", D, idx))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if self.in_title:
            self.title += data
            return
        if self.skip or not data:
            return
        if self.capture is not None:
            self.capture.append(data)
            return
        if self.in_select:
            return
        if self.pre:
            self.runs.append(Run(data, self._style(), self.link))
            if self.link is not None:
                self.link_text += data
            return
        text = re.sub(r"\s+", " ", data.replace("\xa0", " "))
        if not self.runs or self.runs[-1].text.endswith((" ", "\n")):
            text = text.lstrip()
        if text:
            self.runs.append(Run(text, self._style(), self.link))
            if self.link is not None:
                self.link_text += text


def _decode(raw: bytes, charset: str) -> str:
    if not charset:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:2048], re.I)
        charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _clip_note() -> Block:
    return Block("p", True, 0, "", [Run("— cut short: byte budget reached or connection dropped · press + to load the rest —", D, None)], 0)


def _document_from_bytes(final_url: str, raw: bytes, content_type: str, charset: str,
                         status: str, truncated: bool, css_text: str = "") -> Document:
    text = _decode(raw, charset)
    if content_type in ("text/html", "application/xhtml+xml"):
        if CONFIG.get("reader_css", True):
            inline_css, _ = cssmod.collect_sources(text, final_url)
            rules = cssmod.parse_stylesheets(inline_css + "\n" + (css_text or ""))
        else:
            rules = []
        parser = PageParser(final_url, rules, bool(CONFIG.get("adblock", True)))
        try:
            parser.feed(text)
            parser.close()
            parser.flush()
        except Exception as exc:
            raise RuntimeError(f"Could not parse this page: {exc}") from exc
        blocks = parser.blocks
        if truncated:
            blocks.append(_clip_note())
        if not blocks:
            blocks = [Block("p", False, 0, "", [Run("This page has no readable text — it probably needs JavaScript.", D, None)], 0)]
        title = " ".join(parser.title.split()) or parser.h1 or urlparse(final_url).netloc
        return Document(title, final_url, blocks, parser.links, status, content_type, truncated=truncated,
                        forms=parser.forms, css_theme=parser.css_theme, feeds=parser.feeds)
    if "json" in content_type:
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
        except ValueError:
            pass
    blocks = [Block("pre", False, 0, "", [Run(text, C, None)], 0)]
    if truncated:
        blocks.append(_clip_note())
    name = urlparse(final_url).path.rsplit("/", 1)[-1] or urlparse(final_url).netloc
    return Document(name, final_url, blocks, [], status, content_type, truncated=truncated)


# ───────────────────────────── local pages ─────────────────────────────

def _row(style: int, text: str, link: Optional[int] = None, spaced: bool = False) -> Block:
    return Block("pre", spaced, 0, "", [Run(text, style, link)], 0)


def make_list_document(title: str, entries: list) -> Document:
    rows = [_row(H, f"§ {title.upper()}"), _row(D, "Press a number, or select a link and press Enter.")]
    links: list[Link] = []
    for item in entries:
        url = item.get("url", "")
        if not url:
            continue
        label = item.get("title") or item.get("label") or url
        links.append(Link(label, url))
        idx = len(links) - 1
        rows.append(Block("pre", idx == 0, 0, "", [Run(f"{idx + 1:02d}. {label}", A, idx), Run(f" [{idx + 1}]", D, idx)], 0))
        rows.append(_row(D, f"    {url}"))
    if not links:
        rows.append(_row(D, "Nothing here yet.", spaced=True))
    return Document(title, "ryoser://" + title.lower(), rows, links, "LOCAL", "text/plain")


def make_error(url: str, message: str) -> Document:
    rows = [_row(H, "§ COULD NOT LOAD"), _row(N, message, spaced=True), _row(D, url, spaced=True),
            _row(D, "Check the address and your connection, then press r to retry.", spaced=True)]
    return Document("Unable to load page", url, rows, [], "ERROR", "text/plain")


# ───────────────────────────── layout ─────────────────────────────

def display_width(text: str) -> int:
    if text.isascii():
        return len(text)
    return sum(0 if unicodedata.combining(c) else (2 if unicodedata.east_asian_width(c) in ("W", "F") else 1) for c in text)


def chop(text: str, room: int) -> tuple[str, str]:
    used = 0
    for i, ch in enumerate(text):
        w = display_width(ch)
        if used + w > room:
            return text[:i], text[i:]
        used += w
    return text, ""


def focus_blocks(blocks: list, focus: bool) -> list:
    """Reader/focus mode: keep <main>/<article> content, else drop nav/aside/header/footer."""
    if not focus:
        return blocks
    has_main = any(b.zone & 2 for b in blocks)
    if has_main:
        kept = [b for b in blocks if b.zone & 2 and not b.zone & 1]
    else:
        kept = [b for b in blocks if not b.zone & 1]
    total = sum(len(r.text) for b in blocks for r in b.runs)
    kept_chars = sum(len(r.text) for b in kept for r in b.runs)
    if kept_chars < 200 or kept_chars < total * 0.15:     # heuristic misfired: show everything
        return blocks
    return kept


def layout(blocks: list, width: int, focus: bool = False) -> tuple[list, dict]:
    """Wrap styled blocks and preserve CSS containers as terminal box outlines."""
    width = max(8, int(width))
    lines: list[list] = []
    link_line: dict[int, int] = {}
    box_depth = 0

    def note(seg, row: int) -> None:
        if seg[2] is not None and seg[2] not in link_line:
            link_line[seg[2]] = row

    def emit(cur: list) -> None:
        if box_depth:
            left = "│ " * box_depth
            right = " │" * box_depth
            wrapped = [(left, CSS_BORDER, None)]
            wrapped.extend(cur)
            wrapped.append((right, CSS_BORDER, None))
            lines.append(wrapped)
        else:
            lines.append(cur)
        for seg in lines[-1]:
            note(seg, len(lines) - 1)

    def blank() -> None:
        if box_depth:
            emit([])
        elif not lines or lines[-1]:
            lines.append([])

    for block in focus_blocks(blocks, focus):
        if block.kind == "box-start":
            if lines and lines[-1]:
                blank()
            inner = max(2, width - 4 * box_depth)
            emit([("┌" + "─" * max(0, inner - 2) + "┐", CSS_BORDER, None)])
            box_depth += 1
            continue
        if block.kind == "box-end":
            if box_depth:
                box_depth -= 1
                inner = max(2, width - 4 * box_depth)
                emit([("└" + "─" * max(0, inner - 2) + "┘", CSS_BORDER, None)])
            continue
        usable = max(8, width - 4 * box_depth)
        if block.kind == "hr":
            if lines and lines[-1]:
                blank()
            emit([("─" * min(usable, 60), D, None)])
            continue
        if block.spaced and lines and lines[-1]:
            blank()
        if block.kind == "pre":
            cur: list = []
            for run in block.runs:
                for i, part in enumerate(run.text.split("\n")):
                    if i:
                        emit(cur)
                        cur = []
                    if part:
                        lead = " " * block.indent if not cur else ""
                        cur.append((lead + part, run.style, run.link))
            if cur or not block.runs:
                emit(cur)
            continue

        hang = block.indent + display_width(block.prefix)

        def line_start(first: bool) -> list:
            if first and (block.indent or block.prefix):
                return [(" " * block.indent + block.prefix, D, None)]
            return [(" " * hang, N, None)] if (not first and hang) else []

        cur, x, pending, prev = line_start(True), hang, False, None
        for run in block.runs:
            for match in re.finditer(r"\n|[^\S\n]+|\S+", run.text):
                tok = match.group()
                if tok == "\n":
                    emit(cur)
                    cur, x, pending = line_start(False), hang, False
                    continue
                if tok.isspace():
                    pending = x > hang
                    continue
                w = display_width(tok)
                sp = 1 if pending else 0
                glue = not pending and tok[0] in "[↗" and x + w <= usable + 6
                if x + sp + w > usable and x > hang and not glue:
                    emit(cur)
                    cur, x, sp = line_start(False), hang, 0
                while x + sp + w > usable and not glue:
                    head, rest = chop(tok, usable - x - sp)
                    if not head:
                        break
                    cur.append((head, run.style, run.link))
                    note(cur[-1], len(lines))
                    emit(cur)
                    cur, x, sp, tok = line_start(False), hang, 0, rest
                    w = display_width(tok)
                if sp:
                    joined = run.link is not None and run.link == prev
                    cur.append((" ", run.style if joined else N, run.link if joined else None))
                if tok:
                    cur.append((tok, run.style, run.link))
                    note(cur[-1], len(lines))
                x += sp + w
                pending, prev = False, run.link
        if any(seg[0].strip() for seg in cur):
            emit(cur)

    while box_depth:
        box_depth -= 1
        inner = max(2, width - 4 * box_depth)
        emit([("└" + "─" * max(0, inner - 2) + "┘", CSS_BORDER, None)])
    while lines and not lines[-1]:
        lines.pop()
    return lines, link_line

