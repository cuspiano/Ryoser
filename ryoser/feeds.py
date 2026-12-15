"""RSS/Atom feed reader and subscription store for Ryoser."""
from __future__ import annotations
import json, time, xml.etree.ElementTree as ET
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlparse
from .web import A, C, D, Document, H, Link, Run, _row


class FeedStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "feeds.json"
        self.feeds, self.items = [], []
        self.load()

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.feeds = data.get("feeds", [])
            self.items = data.get("items", [])
        except (OSError, ValueError, TypeError):
            self.feeds, self.items = [], []

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"feeds": self.feeds, "items": self.items},
                                        ensure_ascii=False, indent=2), encoding="utf-8")

    def sync_from_config(self, entries):
        known = {f.get("url") for f in self.feeds}
        for entry in entries:
            url = str(entry.get("url") or "").strip()
            if url and url not in known:
                self.feeds.append({"name": str(entry.get("name") or url), "url": url,
                                   "space": str(entry.get("space") or "General")})
                known.add(url)
        self.save()

    def add_feed(self, name, url, space="General"):
        url = url.strip()
        if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
            raise ValueError("Feed URL must be a valid http:// or https:// URL")
        for feed in self.feeds:
            if feed["url"] == url:
                feed.update(name=name or feed["name"], space=space or feed.get("space", "General"))
                self.save(); return
        self.feeds.append({"name": name or url, "url": url, "space": space or "General"})
        self.save()

    def remove_feed(self, target):
        old = len(self.feeds)
        self.feeds = [f for f in self.feeds if f["url"] != target and f["name"] != target]
        if len(self.feeds) != old:
            self.save(); return True
        return False

    def refresh_all(self, timeout=12):
        added, errors, fresh = 0, [], []
        known = {i.get("link") for i in self.items}
        for feed in self.feeds:
            try:
                req = Request(feed["url"], headers={"User-Agent": "Ryoser/0.9 (+RSS)"})
                with urlopen(req, timeout=timeout) as response:
                    raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024: raise ValueError("feed exceeds 2 MiB limit")
                root = ET.fromstring(raw)
                entries = root.findall(".//item")
                atom = False
                if not entries:
                    atom = True
                    entries = [e for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "entry"]
                for entry in entries[:50]:
                    def child(name):
                        el = next((x for x in list(entry) if x.tag.rsplit("}", 1)[-1] == name), None)
                        return (el.text or "").strip() if el is not None else ""
                    title, pub = child("title") or "Untitled", child("pubDate") or child("updated")
                    link = child("link")
                    if atom:
                        link_el = next((x for x in list(entry) if x.tag.rsplit("}",1)[-1] == "link"), None)
                        link = link_el.attrib.get("href", "") if link_el is not None else ""
                    if link and link not in known:
                        known.add(link); fresh.append({"feed": feed["name"], "space": feed.get("space", "General"),
                            "title": title, "link": link, "published": pub, "ts": time.time()}); added += 1
            except Exception as exc:
                errors.append(f"{feed.get('name', 'Feed')}: {str(exc)[:180]}")
        if fresh:
            self.items = (fresh + self.items)[:250]
            self.save()
        return added, errors


def feeds_page(store: FeedStore) -> Document:
    rows = [_row(H, "§ RSS FEEDS & READER STREAM"),
            _row(D, "Enter open article · a add feed · r refresh all · x remove selected feed")]
    links, meta = [], []
    rows.append(_row(H, f"§ SUBSCRIPTIONS ({len(store.feeds)})", spaced=True))
    for f in store.feeds:
        rows.append(_row(C, f"  ● [{f.get('space','General')}] {f['name']}  →  {f['url']}"))
    if not store.feeds: rows.append(_row(D, "  No subscriptions yet. Use feed-add."))
    rows.append(_row(H, f"§ LATEST ITEMS ({len(store.items)})", spaced=True))
    for item in store.items[:100]:
        idx = len(links); links.append(Link(item["title"], item["link"])); meta.append(item["link"])
        rows.append(__import__("ryoser.web", fromlist=["Block"]).Block("pre", False, 0, "", [
            Run(f"  [{item.get('feed','Feed')}] ", D, None), Run(item["title"], A, idx), Run(f" [{idx+1}]", D, idx)], 0))
        if item.get("published"): rows.append(_row(D, "      " + item["published"]))
    return Document("Feeds", "ryoser://feeds", rows, links, "LOCAL", "text/plain", kind="feeds", meta=meta)
