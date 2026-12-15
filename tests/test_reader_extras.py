"""Regression tests for CSS-aware reading, blocking and RSS subscriptions."""
import tempfile
import json
import threading
import unittest
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ryoser import adblock, config, css, rss, web
from ryoser.store import Store


class ReaderCSSTests(unittest.TestCase):
    def test_css_is_adapted_and_nested_boxes_are_balanced(self):
        html = b'''<html><head><title>Styled page</title>
        <style>
          :root { color: #dddddd; }
          body { color: #eeeeee; }
          h1 { color: #ff8800; font-weight: bold; }
          a { color: rgb(20, 120, 220); }
          article.card { background-color: #112233; border: 1px solid #445566; }
          article.inner { border: 1px solid #778899; }
          .hidden-promo { display: none; }
        </style>
        <link rel="alternate" type="application/rss+xml" title="Example feed" href="/feed.xml">
        </head><body><main><h1>Headline</h1>
        <article class="card"><p>Outer panel text.</p>
          <article class="inner"><p>Inner panel text.</p></article>
          <p>After nested panel.</p>
        </article>
        <div class="hidden-promo">CSS hidden advert</div>
        <div id="ad-banner">Ad network banner</div>
        <p id="address">The address field remains visible.</p>
        <a href="https://www.googleadservices.com/pagead/x">Blocked ad link</a>
        <a href="https://example.org/article">Normal link</a>
        </main></body></html>'''
        old = dict(web.CONFIG)
        try:
            web.CONFIG["adblock"] = True
            doc = web._document_from_bytes("https://example.com/page", html,
                                           "text/html", "utf-8", "200 OK", False)
        finally:
            web.CONFIG.clear(); web.CONFIG.update(old)

        text = " ".join(run.text for block in doc.blocks for run in block.runs)
        self.assertIn("Headline", text)
        self.assertIn("Outer panel text", text)
        self.assertIn("After nested panel", text)
        self.assertIn("The address field remains visible", text)
        self.assertNotIn("CSS hidden advert", text)
        self.assertNotIn("Ad network banner", text)
        self.assertNotIn("Blocked ad link", text)
        self.assertEqual(len(doc.feeds), 1)
        self.assertEqual(doc.feeds[0]["url"], "https://example.com/feed.xml")
        self.assertEqual(doc.css_theme["site_text"][0], (238, 238, 238))
        self.assertEqual(doc.css_theme["site_heading"][0], (255, 136, 0))
        self.assertEqual(doc.css_theme["site_link"][0], (20, 120, 220))
        self.assertEqual(doc.css_theme["site_panel"][1], (17, 34, 51))
        self.assertEqual(sum(b.kind == "box-start" for b in doc.blocks), 2)
        self.assertEqual(sum(b.kind == "box-end" for b in doc.blocks), 2)
        lines, _ = web.layout(doc.blocks, 72, focus=False)
        rendered = "\n".join("".join(seg[0] for seg in line) for line in lines)
        self.assertIn("┌", rendered)
        self.assertIn("└", rendered)
        self.assertIn("│", rendered)

    def test_selector_combinators_and_style_limits(self):
        path = [("html", {}), ("body", {"class": "dark"}), ("main", {}), ("p", {"class": "lead"})]
        self.assertTrue(css.matches("html > body.dark main > p.lead", path))
        self.assertFalse(css.matches("html > main p", path))
        self.assertTrue(css.matches(":root", [("html", {})]))
        self.assertFalse(css.matches(":root", [("body", {})]))
        self.assertIsNone(css.color("url(https://bad.example/x)"))
        self.assertLessEqual(len(css.parse_stylesheets("p{color:red}" * 2000)), css.MAX_RULES)

    def test_css_custom_properties_inherit_and_support_fallbacks(self):
        rules = css.parse_stylesheets("""
            :root { --page-ink: #123456; --brand: var(--accent, #abcdef); }
            body { color: var(--page-ink); }
            h1 { color: var(--brand); }
            .override { --page-ink: #fedcba; }
            .override p { color: var(--page-ink); }
            .unsafe { color: var(--missing); background: var(--remote, url(https://bad.example/x)); }
        """)
        root = [("html", {}), ("body", {})]
        self.assertEqual(css.resolve(root, rules)["color"], "#123456")
        heading = root + [("h1", {})]
        self.assertEqual(css.resolve(heading, rules)["color"], "#abcdef")
        overridden = root + [("div", {"class": "override"}), ("p", {})]
        self.assertEqual(css.resolve(overridden, rules)["color"], "#fedcba")
        unsafe = root + [("div", {"class": "unsafe"})]
        unsafe_style = css.resolve(unsafe, rules)
        self.assertEqual(unsafe_style.get("color"), "#123456")  # invalid declaration inherits
        self.assertNotIn("background", unsafe_style)

    def test_external_stylesheet_is_fetched_with_caps(self):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            def log_message(self, *_args):
                pass
            def do_GET(self):
                body = b"article { color: #abcdef; border: 1px solid #123456; }"
                self.send_response(200)
                self.send_header("Content-Type", "text/css; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/theme.css"
            html = f'<link rel="stylesheet" href="{url}">'.encode()
            css_text, wire = web._fetch_page_css(html, "http://127.0.0.1/")
            self.assertIn("#abcdef", css_text)
            self.assertGreater(wire, 0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class AdBlockTests(unittest.TestCase):
    def test_host_and_element_classification_is_conservative(self):
        self.assertTrue(adblock.blocked_url("https://sub.doubleclick.net/ad.js"))
        self.assertFalse(adblock.blocked_url("https://example.com/doubleclick.net"))
        self.assertTrue(adblock.ad_element("div", {"id": "ad-slot"}))
        self.assertFalse(adblock.ad_element("div", {"id": "address-card"}))
        self.assertFalse(adblock.ad_element("div", {"class": "header content"}))


class FeedTests(unittest.TestCase):
    def test_old_feed_database_is_migrated_without_losing_items(self):
        with tempfile.TemporaryDirectory() as root:
            db_path = Path(root) / "ryoser.db"
            db = sqlite3.connect(db_path)
            db.executescript("""
                CREATE TABLE feeds(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL UNIQUE,
                    title TEXT DEFAULT '', site_url TEXT DEFAULT '', added REAL,
                    last_error TEXT DEFAULT ''
                );
                CREATE TABLE feed_items(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    feed_id INTEGER NOT NULL, guid TEXT NOT NULL,
                    title TEXT DEFAULT '', url TEXT NOT NULL,
                    summary TEXT DEFAULT '', published TEXT DEFAULT '',
                    is_read INTEGER DEFAULT 0
                );
                INSERT INTO feeds(url,title,site_url,added)
                    VALUES('https://example.com/feed.xml','Example','https://example.com',1);
                INSERT INTO feed_items(feed_id,guid,title,url,summary,published,is_read)
                    VALUES(1,'old-article','Saved article','https://example.com/old',
                           'Kept summary','2026-12-01',1);
            """)
            db.commit()
            db.close()

            store = Store(Path(root))
            try:
                self.assertEqual(len(store.feeds()), 1)
                saved = store.feed_items()
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0]["title"], "Saved article")
                self.assertEqual(saved[0]["summary"], "Kept summary")
                self.assertEqual(saved[0]["is_read"], 1)
                self.assertEqual(saved[0]["updated"], 0)

                # The migrated table must accept inserts and updates even if
                # an early schema omitted the composite UNIQUE constraint.
                store.save_feed_items(1, [{
                    "guid": "old-article", "title": "Updated saved article",
                    "url": "https://example.com/old", "summary": "Updated summary",
                }])
                self.assertEqual(len(store.feed_items()), 1)
                self.assertEqual(store.feed_items()[0]["title"], "Updated saved article")
                store.save_feed_items(1, [{
                    "guid": "new-article", "title": "New article",
                    "url": "https://example.com/new", "summary": "New summary",
                }])
                self.assertEqual(len(store.feed_items()), 2)
                store.update_feed(1, updated=123.0)
                self.assertEqual(store.feed(1)["updated"], 123.0)
            finally:
                store.close()

    def test_legacy_json_feed_store_imports_groups_and_articles_once(self):
        with tempfile.TemporaryDirectory() as root:
            # Simulate an existing 0.7 subscription without a group, then
            # import the old JSON store into the same SQLite database.
            store = Store(Path(root))
            store.add_feed("https://example.com/feed.xml", "", "General")
            store.close()
            legacy = {
                "feeds": [{"name": "Example News", "url": "https://example.com/feed.xml", "space": "Tech"}],
                "items": [{"feed": "Example News", "space": "Tech", "title": "Legacy story",
                           "link": "https://example.com/story", "published": "2026-12-13", "ts": 123.0}],
            }
            (Path(root) / "feeds.json").write_text(json.dumps(legacy), encoding="utf-8")
            store = Store(Path(root))
            try:
                self.assertEqual(len(store.feeds()), 1)
                self.assertEqual(store.feeds()[0]["title"], "Example News")
                self.assertEqual(store.feeds()[0]["space"], "Tech")
                items = store.feed_items()
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["title"], "Legacy story")
                self.assertTrue((Path(root) / "feeds.json.imported").exists())
            finally:
                store.close()

    def test_rss_and_atom_parsing(self):
        rss_doc = b'''<?xml version="1.0"?><rss version="2.0"><channel>
          <title>Example RSS</title><link>https://example.com/</link>
          <item><guid>one</guid><title>One</title><link>/one</link>
            <description><![CDATA[<p>Hello <b>world</b></p>]]></description>
            <pubDate>Sun, 13 Dec 2026 10:00:00 +0000</pubDate></item>
        </channel></rss>'''
        parsed = rss.parse_feed(rss_doc, "https://example.com/feed.xml")
        self.assertEqual(parsed["title"], "Example RSS")
        self.assertEqual(parsed["items"][0]["url"], "https://example.com/one")
        self.assertEqual(parsed["items"][0]["summary"], "Hello world")

        atom = b'''<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom example</title>
          <link href="https://atom.example/"/><entry><id>tag:atom.example,1</id>
          <title>Entry</title><link href="/entry"/><summary>Summary</summary>
          <updated>2026-12-13T10:00:00Z</updated></entry></feed>'''
        parsed_atom = rss.parse_feed(atom, "https://atom.example/feed")
        self.assertEqual(parsed_atom["title"], "Atom example")
        self.assertEqual(parsed_atom["items"][0]["url"], "https://atom.example/entry")
        with self.assertRaises(ValueError):
            rss.parse_feed(b'<!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss/>',
                           "https://example.com/feed")

    def test_feed_storage_and_unread_state(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root))
            try:
                feed_id, created = store.add_feed("https://example.com/feed.xml", "Example")
                self.assertTrue(created)
                same_id, created_again = store.add_feed("https://example.com/feed.xml")
                self.assertFalse(created_again)
                self.assertEqual(feed_id, same_id)
                count = store.save_feed_items(feed_id, [{
                    "guid": "item-1", "title": "Headline", "url": "https://example.com/1",
                    "summary": "Summary", "published": "2026-12-13T10:00:00+00:00"}])
                self.assertEqual(count, 1)
                self.assertEqual(len(store.feed_items(unread_only=True)), 1)
                item_id = store.feed_items()[0]["id"]
                store.mark_feed_item_read(item_id)
                self.assertEqual(store.feed_items(unread_only=True), [])
                store.remove_feed(feed_id)
                self.assertEqual(store.feeds(), [])
                self.assertEqual(store.feed_items(), [])
            finally:
                store.close()

    def test_lua_controls_search_tabs_and_feeds(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.lua"
            path.write_text('''
                ryoser.search.default = "https://search.example/find?q=%s"
                ryoser.opt.tab_layout = "vertical"
                ryoser.opt.tab_sidebar_width = 30
                ryoser.opt.reader_css = true
                ryoser.opt.adblock = true
                ryoser.rss.auto_discover = false
                ryoser.rss.feeds = { "https://example.com/rss", "https://example.org/atom" }
            ''', encoding="utf-8")
            cfg = config.Config.load(path)
            self.assertEqual(cfg.errors, [])
            self.assertEqual(cfg.search_default, "https://search.example/find?q=%s")
            self.assertEqual(cfg.get("tab_layout"), "vertical")
            self.assertEqual(cfg.get("tab_sidebar_width"), 30)
            self.assertFalse(cfg.rss_auto_discover)
            self.assertEqual(cfg.rss_feeds, ["https://example.com/rss", "https://example.org/atom"])


if __name__ == "__main__":
    unittest.main()
