"""Web engine tests (fetch, cache, parse, layout)."""
import gzip, importlib.util, os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ryoser import web as reader

PAGE = """<html><head><title>T</title><script>x()</script><style>p{}</style></head><body>
<nav><a href="/nav">Navigation link</a></nav>
<main><h1>Hello</h1><p>Some <b>bold</b> text with a <a href="/two?utm_source=x&id=3#f">link</a>.</p>
<ul><li>one</li><li>two</li></ul><pre>  code
 here</pre>""" + "<p>" + "filler text " * 40 + "</p></main><footer><a href='/foot'>Footer link</a></footer></body></html>"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits = []
    conns = set()

    def log_message(self, *a):
        pass

    def do_GET(self):
        Handler.hits.append((self.path, self.headers.get("If-None-Match")))
        Handler.conns.add(self.client_address)
        if self.path == "/redir":
            self.send_response(302); self.send_header("Location", "/page"); self.send_header("Content-Length", "0"); self.end_headers(); return
        if self.path == "/bin":
            body = b"\x00" * 100000
            self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        body = gzip.compress(PAGE.encode())
        if self.headers.get("If-None-Match") == '"v1"':
            self.send_response(304); self.send_header("Content-Length", "0"); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Encoding", "gzip")
        self.send_header("ETag", '"v1"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class NetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        reader.CACHE_DIR = Path(cls.tmp.name)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.tmp.cleanup()

    def setUp(self):
        Handler.hits.clear(); Handler.conns.clear(); [c.close() for l in reader.POOL.idle.values() for c, _ in l]; reader.POOL.idle.clear()
        for f in Path(self.tmp.name).glob("*"):
            f.unlink()

    def test_fetch_gzip_then_conditional_304(self):
        doc = reader.fetch_document(self.base + "/page")
        self.assertEqual(doc.source, "net")
        self.assertLess(doc.wire, len(PAGE))                       # gzip actually saved bytes
        doc2 = reader.fetch_document(self.base + "/page")
        self.assertEqual(doc2.source, "304")
        self.assertLess(doc2.wire, 600)
        self.assertEqual(Handler.hits[-1][1], '"v1"')

    def test_keepalive_reuses_connection(self):
        reader.fetch_document(self.base + "/a")
        reader.fetch_document(self.base + "/b", force=True)
        self.assertEqual(len(Handler.conns), 1)

    def test_redirect_followed(self):
        doc = reader.fetch_document(self.base + "/redir")
        self.assertTrue(doc.url.endswith("/page"))

    def test_binary_refused_from_headers(self):
        before = reader.STATS.wire
        with self.assertRaises(reader.NotText) as ctx:
            reader.fetch_document(self.base + "/bin")
        self.assertEqual(ctx.exception.ctype, "application/octet-stream")
        self.assertLess(reader.STATS.wire - before, 2000)           # body never read

    def test_binary_handed_to_callback(self):
        got = []
        def adopt(resp, ctype):
            got.append((ctype, len(resp.read(1 << 20))))
            resp.close(reusable=False)
            return reader.Document("x", resp.url, [], kind="download")
        doc = reader.fetch_document(self.base + "/bin", on_binary=adopt)
        self.assertEqual(doc.kind, "download")
        self.assertEqual(got, [("application/octet-stream", 100000)])


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.doc = reader._document_from_bytes("http://x.test/", PAGE.encode(), "text/html", "utf-8", "200 OK", False)

    def test_title_links_and_tracking(self):
        self.assertEqual(self.doc.title, "T")
        urls = [l.url for l in self.doc.links]
        self.assertIn("http://x.test/two?id=3", urls)               # utm stripped, fragment dropped

    def test_scripts_and_styles_skipped(self):
        text = " ".join(r.text for b in self.doc.blocks for r in b.runs)
        self.assertNotIn("x()", text)
        self.assertNotIn("p{}", text)

    def test_focus_mode_drops_boilerplate(self):
        full = reader.layout(self.doc.blocks, 80, focus=False)[0]
        focused = reader.layout(self.doc.blocks, 80, focus=True)[0]
        join = lambda ls: "\n".join("".join(s[0] for s in l) for l in ls)
        self.assertIn("Navigation link", join(full))
        self.assertNotIn("Navigation link", join(focused))
        self.assertNotIn("Footer link", join(focused))
        self.assertIn("Hello", join(focused))

    def test_layout_wraps_and_tracks_links(self):
        lines, link_line = reader.layout(self.doc.blocks, 40, focus=True)
        self.assertTrue(all(sum(reader.display_width(s[0]) for s in l) <= 46 for l in lines))
        self.assertTrue(link_line)

    def test_wide_chars_and_long_words(self):
        blocks = [reader.Block("p", False, 0, "", [reader.Run("日本語" * 20 + " " + "x" * 200, 0, None)], 0)]
        lines, _ = reader.layout(blocks, 30)
        self.assertTrue(all(sum(reader.display_width(s[0]) for s in l) <= 30 for l in lines))


class InputTests(unittest.TestCase):
    def test_reader_normalize(self):
        n = reader.normalize_input
        self.assertEqual(n("example.com")[0], "https://example.com")
        self.assertEqual(n("localhost:8000")[0], "http://localhost:8000")
        self.assertTrue(n("hello world")[1])
        self.assertTrue(n("? cats")[0].startswith("https://html.duckduckgo.com/html/"))
        with self.assertRaises(ValueError):
            n("ftp://x.test")

    def test_ddg_redirect_unwrapped(self):
        u = "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa%3Futm_source%3Dz&rut=1"
        self.assertEqual(reader.clean_url(u), "https://example.com/a")


if __name__ == "__main__":
    unittest.main()
