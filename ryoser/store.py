"""ryoser.store — history, bookmarks, downloads records and settings (SQLite, stdlib)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

DEFAULT_SETTINGS = {
    "engine": "reader",        # engine for new tabs: reader | carbonyl | browsh
    "focus": True,             # reader focus mode (main content only)
    "downloads_dir": "",       # empty → ~/Downloads/ryoser
    "warn_heavy": True,        # confirm before starting Carbonyl / Browsh (far more data than the reader)
    "budget_kb": 256,          # max compressed bytes fetched per page
    "session_mb": 0,           # warn when this session's traffic passes N MB (0 = off)
    "offline": False,
}


def default_downloads_dir() -> Path:
    env = os.environ.get("RYOSER_DOWNLOAD_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / "Downloads" / "ryoser"


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.overrides: dict = {}      # values from config.lua win over stored settings
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.root / "ryoser.db"), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS history(
                    url TEXT PRIMARY KEY, title TEXT DEFAULT '', visits INTEGER DEFAULT 1,
                    first REAL, last REAL, engine TEXT DEFAULT 'reader');
                CREATE INDEX IF NOT EXISTS history_last ON history(last DESC);
                CREATE TABLE IF NOT EXISTS bookmarks(
                    url TEXT PRIMARY KEY, title TEXT DEFAULT '', added INTEGER);
                CREATE TABLE IF NOT EXISTS downloads(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT, name TEXT, path TEXT,
                    total INTEGER DEFAULT 0, got INTEGER DEFAULT 0, status TEXT DEFAULT 'active',
                    error TEXT DEFAULT '', started INTEGER, finished INTEGER);
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS queue(
                    url TEXT PRIMARY KEY, title TEXT DEFAULT '', added REAL,
                    status TEXT DEFAULT 'pending', error TEXT DEFAULT '', bytes INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS feeds(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE,
                    title TEXT DEFAULT '', site_url TEXT DEFAULT '', space TEXT DEFAULT 'General', added REAL,
                    updated REAL DEFAULT 0, last_error TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS feed_items(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, feed_id INTEGER NOT NULL,
                    guid TEXT NOT NULL, title TEXT DEFAULT '', url TEXT NOT NULL,
                    summary TEXT DEFAULT '', published TEXT DEFAULT '', is_read INTEGER DEFAULT 0,
                    updated REAL DEFAULT 0, UNIQUE(feed_id, guid));
            """)
            # CREATE TABLE IF NOT EXISTS does not add columns to databases created
            # by an earlier Ryoser build. Migrate those tables before creating
            # indexes or running queries that refer to the newer feed columns.
            self._migrate_feed_schema()
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS feed_items_recent ON feed_items(updated DESC)"
            )
            # a crash can leave downloads "active" forever
            self.db.execute("UPDATE downloads SET status='interrupted' WHERE status='active'")
            self.db.commit()
        self._import_legacy()
        self._import_legacy_feeds()

    def _migrate_feed_schema(self) -> None:
        """Bring feed tables from early 0.8 builds up to the current schema.

        SQLite's ``CREATE TABLE IF NOT EXISTS`` leaves an existing table exactly
        as it was. In particular, early feed databases did not have the
        ``updated`` columns. Keep this migration additive so existing feeds,
        articles and read states survive upgrades.
        """
        additions = {
            "feeds": {
                "title": "TEXT DEFAULT ''",
                "site_url": "TEXT DEFAULT ''",
                "space": "TEXT DEFAULT 'General'",
                "added": "REAL DEFAULT 0",
                "updated": "REAL DEFAULT 0",
                "last_error": "TEXT DEFAULT ''",
            },
            "feed_items": {
                "feed_id": "INTEGER NOT NULL DEFAULT 0",
                "guid": "TEXT NOT NULL DEFAULT ''",
                "title": "TEXT DEFAULT ''",
                "url": "TEXT NOT NULL DEFAULT ''",
                "summary": "TEXT DEFAULT ''",
                "published": "TEXT DEFAULT ''",
                "is_read": "INTEGER NOT NULL DEFAULT 0",
                "updated": "REAL NOT NULL DEFAULT 0",
            },
        }
        for table, columns in additions.items():
            present = {
                row["name"]
                for row in self.db.execute(f"PRAGMA table_info({table})")
            }
            for name, declaration in columns.items():
                if name not in present:
                    self.db.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"
                    )

        self.db.commit()

    # ── settings ──
    def setting(self, key: str):
        if key in self.overrides:
            return self.overrides[key]
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return DEFAULT_SETTINGS.get(key)
        try:
            return json.loads(row["value"])
        except ValueError:
            return DEFAULT_SETTINGS.get(key)

    def set_setting(self, key: str, value) -> None:
        with self.lock:
            self.db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, json.dumps(value)))
            self.db.commit()

    @property
    def downloads_dir(self) -> Path:
        value = self.setting("downloads_dir")
        return Path(value).expanduser() if value else default_downloads_dir()

    # ── history ──
    def add_visit(self, url: str, title: str = "", engine: str = "reader") -> None:
        now = time.time()
        with self.lock:
            self.db.execute("""
                INSERT INTO history(url,title,visits,first,last,engine) VALUES(?,?,1,?,?,?)
                ON CONFLICT(url) DO UPDATE SET visits=visits+1, last=excluded.last, engine=excluded.engine,
                    title=CASE WHEN excluded.title!='' THEN excluded.title ELSE title END""",
                (url, title or "", now, now, engine))
            self.db.commit()

    def set_title(self, url: str, title: str) -> None:
        if not title:
            return
        with self.lock:
            self.db.execute("UPDATE history SET title=? WHERE url=?", (title, url))
            self.db.commit()

    def recent(self, limit: int = 200, query: str = "") -> list:
        sql, args = "SELECT * FROM history", []
        terms = query.lower().split()
        if terms:
            sql += " WHERE " + " AND ".join("(lower(url) LIKE ? OR lower(title) LIKE ?)" for _ in terms)
            for t in terms:
                args += [f"%{t}%", f"%{t}%"]
        sql += " ORDER BY last DESC, rowid DESC LIMIT ?"
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args + [limit])]

    def suggest(self, text: str, limit: int = 8) -> list:
        """Omnibox completions: frecency-ish ordering (visits, then recency)."""
        terms = text.lower().split()
        if not terms:
            return []
        sql = "SELECT * FROM history WHERE " + " AND ".join("(lower(url) LIKE ? OR lower(title) LIKE ?)" for _ in terms)
        args = [x for t in terms for x in (f"%{t}%", f"%{t}%")]
        sql += " ORDER BY visits DESC, last DESC LIMIT ?"
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args + [limit])]

    def delete_history(self, url: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM history WHERE url=?", (url,))
            self.db.commit()

    def clear_history(self) -> int:
        with self.lock:
            n = self.db.execute("SELECT COUNT(*) FROM history").fetchone()[0]
            self.db.execute("DELETE FROM history")
            self.db.commit()
        return n

    # ── bookmarks ──
    def is_bookmarked(self, url: str) -> bool:
        with self.lock:
            return self.db.execute("SELECT 1 FROM bookmarks WHERE url=?", (url,)).fetchone() is not None

    def toggle_bookmark(self, url: str, title: str = "") -> bool:
        with self.lock:
            if self.is_bookmarked(url):
                self.db.execute("DELETE FROM bookmarks WHERE url=?", (url,))
                self.db.commit()
                return False
            self.db.execute("INSERT INTO bookmarks(url,title,added) VALUES(?,?,?)", (url, title, int(time.time())))
            self.db.commit()
            return True

    def bookmarks(self) -> list:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM bookmarks ORDER BY added DESC")]

    def remove_bookmark(self, url: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM bookmarks WHERE url=?", (url,))
            self.db.commit()

    # ── downloads ──
    def add_download(self, url: str, name: str, path: str, total: int = 0) -> int:
        with self.lock:
            cur = self.db.execute("INSERT INTO downloads(url,name,path,total,started) VALUES(?,?,?,?,?)",
                                  (url, name, path, total, int(time.time())))
            self.db.commit()
            return cur.lastrowid

    def update_download(self, dl_id: int, **fields) -> None:
        if not fields:
            return
        keys = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE downloads SET {keys} WHERE id=?", list(fields.values()) + [dl_id])
            self.db.commit()

    def downloads(self, limit: int = 200) -> list:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM downloads ORDER BY id DESC LIMIT ?", (limit,))]

    def download(self, dl_id: int) -> Optional[dict]:
        with self.lock:
            row = self.db.execute("SELECT * FROM downloads WHERE id=?", (dl_id,)).fetchone()
        return dict(row) if row else None

    def delete_download(self, dl_id: int) -> None:
        with self.lock:
            self.db.execute("DELETE FROM downloads WHERE id=?", (dl_id,))
            self.db.commit()

    # ── read-later queue: URLs to fetch when the connection allows, then keep for offline reading ──
    def queue_add(self, url: str, title: str = "") -> bool:
        with self.lock:
            if self.db.execute("SELECT 1 FROM queue WHERE url=?", (url,)).fetchone():
                self.db.execute("UPDATE queue SET status='pending', error='' WHERE url=? AND status!='done'", (url,))
                self.db.commit()
                return False
            self.db.execute("INSERT INTO queue(url,title,added) VALUES(?,?,?)", (url, title, time.time()))
            self.db.commit()
            return True

    def queue_list(self) -> list:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM queue ORDER BY added")]

    def queue_update(self, url: str, **fields) -> None:
        keys = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE queue SET {keys} WHERE url=?", list(fields.values()) + [url])
            self.db.commit()

    def queue_remove(self, url: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM queue WHERE url=?", (url,))
            self.db.commit()

    # ── RSS / Atom feeds ──
    def add_feed(self, url: str, title: str = "", space: str = "General") -> tuple[int, bool]:
        now = time.time()
        title = str(title or "")[:240]
        space = str(space or "General")[:80]
        with self.lock:
            row = self.db.execute("SELECT id FROM feeds WHERE url=?", (url,)).fetchone()
            if row:
                if title:
                    self.db.execute("UPDATE feeds SET title=? WHERE id=? AND (title='' OR title IS NULL)", (title, row["id"]))
                if space:
                    self.db.execute("UPDATE feeds SET space=? WHERE id=? AND (space='' OR space='General' OR space IS NULL)", (space, row["id"]))
                self.db.commit()
                return int(row["id"]), False
            cur = self.db.execute("INSERT INTO feeds(url,title,space,added) VALUES(?,?,?,?)", (url, title, space, now))
            self.db.commit()
            return int(cur.lastrowid), True

    def feeds(self) -> list:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM feeds ORDER BY added DESC, id DESC")]

    def feed(self, feed_id: int) -> Optional[dict]:
        with self.lock:
            row = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        return dict(row) if row else None

    def update_feed(self, feed_id: int, **fields) -> None:
        allowed = {"title", "site_url", "space", "updated", "last_error"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return
        keys = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE feeds SET {keys} WHERE id=?", list(fields.values()) + [feed_id])
            self.db.commit()

    def save_feed_items(self, feed_id: int, items: list) -> int:
        now = time.time()
        rows = [(feed_id, str(x.get("guid") or x.get("url") or "")[:1000],
                 str(x.get("title") or "")[:400], str(x.get("url") or ""),
                 str(x.get("summary") or "")[:1000], str(x.get("published") or "")[:80], now)
                for x in items if x.get("url") and (x.get("guid") or x.get("url"))]
        with self.lock:
            before = self.db.total_changes
            for row in rows:
                feed_id, guid, title, url, summary, published, updated = row
                changed = self.db.execute("""
                    UPDATE feed_items
                    SET title=?, url=?, summary=?, published=?, updated=?
                    WHERE feed_id=? AND guid=?
                """, (title, url, summary, published, updated, feed_id, guid))
                if changed.rowcount == 0:
                    self.db.execute("""
                        INSERT INTO feed_items(
                            feed_id,guid,title,url,summary,published,updated
                        ) VALUES(?,?,?,?,?,?,?)
                    """, row)
            self.db.commit()
            return self.db.total_changes - before

    def feed_items(self, limit: int = 300, unread_only: bool = False) -> list:
        sql = """SELECT i.*, f.title AS feed_title, f.url AS feed_url
                 FROM feed_items i JOIN feeds f ON f.id=i.feed_id"""
        if unread_only:
            sql += " WHERE i.is_read=0"
        sql += " ORDER BY i.updated DESC, i.id DESC LIMIT ?"
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, (limit,))]

    def mark_feed_item_read(self, item_id: int, read: bool = True) -> None:
        with self.lock:
            self.db.execute("UPDATE feed_items SET is_read=? WHERE id=?", (1 if read else 0, item_id))
            self.db.commit()

    def remove_feed(self, feed_id: int) -> None:
        with self.lock:
            self.db.execute("DELETE FROM feed_items WHERE feed_id=?", (feed_id,))
            self.db.execute("DELETE FROM feeds WHERE id=?", (feed_id,))
            self.db.commit()

    # ── migration from ryoser 0.4 state.json ──
    def _import_legacy(self) -> None:
        legacy = self.root / "state.json"
        if not legacy.exists():
            return
        try:
            data = json.loads(legacy.read_text(encoding="utf-8"))
            with self.lock:
                for b in data.get("bookmarks", []):
                    if b.get("url"):
                        self.db.execute("INSERT OR IGNORE INTO bookmarks(url,title,added) VALUES(?,?,?)",
                                        (b["url"], b.get("title", ""), int(time.time())))
                for h in data.get("history", []):
                    if h.get("url"):
                        t = int(h.get("time", time.time()))
                        self.db.execute("INSERT OR IGNORE INTO history(url,title,visits,first,last,engine) VALUES(?,?,1,?,?,'reader')",
                                        (h["url"], h.get("title", ""), t, t))
                self.db.commit()
            legacy.rename(self.root / "state.json.imported")
        except (OSError, ValueError):
            pass

    def _import_legacy_feeds(self) -> None:
        """Import the 0.7 feeds.json subscription/article store into SQLite once.

        The source file is renamed only after a successful transaction. The old file is
        retained as feeds.json.imported for manual recovery and duplicate checking.
        """
        source = self.root / "feeds.json"
        if not source.exists():
            return
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
            legacy_feeds = data.get("feeds", []) if isinstance(data, dict) else []
            legacy_items = data.get("items", []) if isinstance(data, dict) else []
            if not isinstance(legacy_feeds, list) or not isinstance(legacy_items, list):
                return
            with self.lock:
                feed_ids = {}
                for entry in legacy_feeds[:200]:
                    if not isinstance(entry, dict):
                        continue
                    url = str(entry.get("url") or "").strip()
                    if not url.startswith(("http://", "https://")) or len(url) > 2048:
                        continue
                    name = str(entry.get("name") or url)[:240]
                    space = str(entry.get("space") or "General")[:80]
                    row = self.db.execute("SELECT id FROM feeds WHERE url=?", (url,)).fetchone()
                    if row:
                        feed_id = int(row["id"])
                        self.db.execute(
                            "UPDATE feeds SET title=CASE WHEN title='' THEN ? ELSE title END, "
                            "space=CASE WHEN space='' OR space='General' OR space IS NULL THEN ? ELSE space END "
                            "WHERE id=?",
                            (name, space, feed_id),
                        )
                    else:
                        cur = self.db.execute(
                            "INSERT INTO feeds(url,title,space,added) VALUES(?,?,?,?)",
                            (url, name, space, time.time()),
                        )
                        feed_id = int(cur.lastrowid)
                    feed_ids[name] = feed_id
                    feed_ids[url] = feed_id
                for entry in legacy_items[:1000]:
                    if not isinstance(entry, dict):
                        continue
                    link = str(entry.get("link") or "").strip()
                    if not link.startswith(("http://", "https://")) or len(link) > 4096:
                        continue
                    feed_key = str(entry.get("feed") or "")
                    feed_id = feed_ids.get(feed_key)
                    if feed_id is None:
                        continue
                    guid = link[:1000]
                    exists = self.db.execute(
                        "SELECT 1 FROM feed_items WHERE feed_id=? AND guid=? LIMIT 1", (feed_id, guid)
                    ).fetchone()
                    if not exists:
                        self.db.execute(
                            "INSERT INTO feed_items(feed_id,guid,title,url,summary,published,is_read,updated) "
                            "VALUES(?,?,?,?,?,?,0,?)",
                            (feed_id, guid, str(entry.get("title") or "")[:400], link, "",
                             str(entry.get("published") or "")[:80], float(entry.get("ts") or time.time())),
                        )
                self.db.commit()
            backup = source.with_name("feeds.json.imported")
            suffix = 1
            while backup.exists():
                backup = source.with_name(f"feeds.json.imported.{suffix}")
                suffix += 1
            source.rename(backup)
        except (OSError, ValueError, TypeError, sqlite3.Error):
            try:
                self.db.rollback()
            except sqlite3.Error:
                pass
            return

    def close(self) -> None:
        with self.lock:
            self.db.commit()
            self.db.close()
