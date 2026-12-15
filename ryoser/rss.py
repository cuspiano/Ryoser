"""RSS 2.0 / RDF / Atom parsing and fetching for Ryoser's local feed reader."""
from __future__ import annotations

import email.utils
import re
import time
import xml.etree.ElementTree as ET
from html import unescape
from urllib.parse import urljoin, urlparse

from . import web

MAX_FEED_BYTES = 1024 * 1024
MAX_ITEMS = 60


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child(node, name: str):
    return next((x for x in list(node) if _local(x.tag) == name), None)


def _text(node, name: str, default: str = "") -> str:
    child = _child(node, name)
    if child is None:
        return default
    return " ".join("".join(child.itertext()).split()) or default


def _clean_html(value: str, limit: int = 700) -> str:
    value = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", value or "")
    value = re.sub(r"(?s)<[^>]+>", " ", value)
    value = unescape(value)
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _date(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        return parsed.isoformat()
    except (TypeError, ValueError, OverflowError):
        return value[:80]


def _entry_link(node) -> str:
    # Atom links are attributes, RSS uses a <link> text node.
    for child in list(node):
        if _local(child.tag) == "link":
            href = child.attrib.get("href")
            if href and child.attrib.get("rel", "alternate") == "alternate":
                return href.strip()
            value = "".join(child.itertext()).strip()
            if value:
                return value
    return ""


def parse_feed(raw: bytes, feed_url: str) -> dict:
    if not raw or len(raw) > MAX_FEED_BYTES:
        raise ValueError("Feed is empty or exceeds the 1 MiB safety limit")
    # ElementTree does not resolve external entities, and explicit declarations are rejected.
    head = raw[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise ValueError("Unsafe XML declaration in feed")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid RSS/Atom XML: {exc}") from exc

    root_name = _local(root.tag)
    channel = _child(root, "channel") if root_name in ("rss", "rdf") else root
    channel = channel if channel is not None else root
    title = _text(channel, "title", urlparse(feed_url).netloc or feed_url)
    site_url = urljoin(feed_url, _text(channel, "link", "")) if _text(channel, "link", "") else feed_url
    items_node = None
    if root_name == "rss":
        items_node = _child(channel, "items")
        items = [n for n in list(channel) if _local(n.tag) == "item"]
    elif root_name == "rdf":
        items = [n for n in list(root) if _local(n.tag) == "item"]
    elif root_name == "feed":
        items = [n for n in list(root) if _local(n.tag) == "entry"]
        site_link = _entry_link(root)
        if site_link:
            site_url = urljoin(feed_url, site_link)
    else:
        raise ValueError("Unsupported feed format (expected RSS 2.0, RDF or Atom)")

    output = []
    for item in items[:MAX_ITEMS]:
        item_title = _text(item, "title", "(untitled entry)")
        link = _entry_link(item)
        if not link and _local(root.tag) == "feed":
            link = _text(item, "id", "")
        link = urljoin(feed_url, link) if link else ""
        p = urlparse(link)
        if p.scheme not in ("http", "https") or not p.netloc:
            continue
        description = (_text(item, "description") or _text(item, "summary") or
                       _text(item, "encoded") or _text(item, "content"))
        if not description:
            for child in list(item):
                if _local(child.tag) in ("description", "summary", "content", "encoded"):
                    description = "".join(child.itertext())
                    break
        guid = _text(item, "guid") or _text(item, "id") or link
        published = (_text(item, "pubdate") or _text(item, "published") or
                     _text(item, "updated") or _text(item, "date"))
        output.append({
            "guid": guid[:1000], "title": item_title[:400], "url": link,
            "summary": _clean_html(description), "published": _date(published),
        })
    return {"title": title[:240], "site_url": site_url, "items": output}


def fetch_feed(url: str) -> tuple[dict, int]:
    """Fetch a single feed, returning (parsed feed, wire byte count)."""
    web.safe_url(url)
    if web.CONFIG.get("offline"):
        raise RuntimeError("Offline mode — feed refresh needs a network connection")
    headers = {
        "User-Agent": web.CONFIG.get("user_agent") or web.USER_AGENT,
        "Accept": "application/atom+xml,application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.1",
        "Accept-Language": web.CONFIG.get("accept_language") or "en",
        "Accept-Encoding": "gzip, deflate",
    }
    resp = web._get_with_retry(web.wire_url(url), headers)
    overhead = len(str(resp.headers)) + resp.req_bytes
    try:
        ctype = resp.headers.get_content_type()
        if ctype not in ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml", "application/rdf+xml", "text/plain"):
            raise RuntimeError(f"Not an RSS/Atom feed (server returned {ctype})")
        encoding = (resp.headers.get("Content-Encoding") or "identity").lower()
        body, wire, truncated = web.read_body(resp, encoding, MAX_FEED_BYTES)
        if truncated:
            raise RuntimeError("Feed exceeds the 1 MiB safety limit or was cut short")
        parsed = parse_feed(body, resp.url)
        spent = wire + overhead
        web.STATS.add(wire=spent, raw=len(body))
        return parsed, spent
    finally:
        resp.close(reusable=False)
