"""The project's core promise: useful text over a slow, flaky or absent connection, in as few bytes as possible."""
import gzip, os, subprocess, sys, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ryoser import web
from ryoser.store import Store

ROOT = Path(__file__).resolve().parent.parent
WORDS = " ".join(f"word{i}" for i in range(20000))               # ~170 KB of incompressible-ish text
BIG = f"<html><head><title>Big</title></head><body><main><h1>Big page</h1><p>{WORDS}</p></main></body></html>".encode()
SMALL = b"<html><head><title>Small</title></head><body><main><h1>Small page</h1><p>hello offline world</p></main></body></html>"


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits = 0

    def log_message(self, *a): pass

    def do_GET(self):
        H.hits += 1
        if self.path == "/drop":                                  # promises 100 KB, delivers ~20 KB, then dies
            self.send_response(200); self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", "100000"); self.end_headers()
            self.wfile.write(b"<html><head><title>Partial</title></head><body><main><h1>Partial</h1><p>" + b"alpha " * 3500)
            self.wfile.flush(); self.close_connection = True
            return
        body = BIG if self.path == "/big" else SMALL
        self.send_response(200); self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


class LowDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        web.CACHE_DIR = Path(self.tmp.name)
        web.CONFIG.update(offline=False, budget=256 * 1024, retries=0)
        web.POOL.idle.clear()
        H.hits = 0
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        try: self.srv.shutdown(); self.srv.server_close()
        except Exception: pass
        web.CONFIG.update(offline=False, budget=256 * 1024, retries=2)
        self.tmp.cleanup()

    def test_budget_cuts_a_big_page_and_load_more_gets_the_rest(self):
        doc = web.fetch_document(self.base + "/big", budget=32 * 1024)
        self.assertTrue(doc.truncated)
        self.assertLess(doc.wire, 40 * 1024)                      # we did not pay for the whole page
        self.assertIn("cut short", " ".join(r.text for b in doc.blocks for r in b.runs))
        full = web.fetch_document(self.base + "/big", force=True, budget=1 << 20)
        self.assertFalse(full.truncated)
        self.assertGreater(full.wire, doc.wire)

    def test_dropped_connection_still_shows_the_partial_page(self):
        doc = web.fetch_document(self.base + "/drop")
        self.assertTrue(doc.truncated)
        self.assertEqual(doc.title, "Partial")
        self.assertIn("alpha", " ".join(r.text for b in doc.blocks for r in b.runs))

    def test_stale_copy_when_network_dies(self):
        web.fetch_document(self.base + "/small")
        self.srv.shutdown(); self.srv.server_close()
        web.POOL.idle.clear()
        doc = web.fetch_document(self.base + "/small", force=True)
        self.assertEqual(doc.source, "stale")
        self.assertEqual(doc.title, "Small")
        with self.assertRaises(RuntimeError):                     # never fetched → honest error
            web.fetch_document(self.base + "/unknown", force=True)

    def test_retries_recover_from_a_flaky_start(self):
        web.CONFIG["retries"] = 2
        port = self.srv.server_address[1]
        self.srv.shutdown(); self.srv.server_close()
        def revive():
            time.sleep(0.4)
            srv = ThreadingHTTPServer(("127.0.0.1", port), H)
            self.srv = srv; srv.serve_forever()
        threading.Thread(target=revive, daemon=True).start()
        doc = web.fetch_document(f"http://127.0.0.1:{port}/small")
        self.assertEqual(doc.title, "Small")

    def test_offline_mode_never_touches_the_network(self):
        web.fetch_document(self.base + "/small")
        hits = H.hits
        web.CONFIG["offline"] = True
        doc = web.fetch_document(self.base + "/small", force=True)
        self.assertEqual((doc.source, doc.wire, H.hits), ("offline", 0, hits))
        with self.assertRaises(RuntimeError) as ctx:
            web.fetch_document(self.base + "/other")
        self.assertIn("isn't saved", str(ctx.exception))
        self.assertEqual(H.hits, hits)

    def test_pinned_pages_survive_pruning_and_refresh(self):
        web.fetch_document(self.base + "/small")
        self.assertTrue(web.cache_pin(self.base + "/small", "Small"))
        web.CACHE_MAX_FILES = 0
        try:
            web.cache_prune()
        finally:
            web.CACHE_MAX_FILES = 400
        self.assertEqual([e["title"] for e in web.cache_pinned()], ["Small"])
        web.fetch_document(self.base + "/small", force=True)         # a refresh must not un-save it
        self.assertEqual(len(web.cache_pinned()), 1)
        web.cache_unpin(self.base + "/small")
        self.assertEqual(web.cache_pinned(), [])

    def test_queue_store(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d))
            self.assertTrue(st.queue_add("http://a/", "A")); self.assertFalse(st.queue_add("http://a/", "A"))
            st.queue_update("http://a/", status="done", bytes=1234)
            self.assertEqual(st.queue_list()[0]["bytes"], 1234)
            st.queue_remove("http://a/"); self.assertEqual(st.queue_list(), [])

    def test_cli_save_then_offline_dump(self):
        env = dict(os.environ, RYOSER_HOME=self.tmp.name + "/h")
        run = lambda *a: subprocess.run([sys.executable, "-m", "ryoser", *a], cwd=ROOT, env=env, capture_output=True, text=True)
        out = run("--save", self.base + "/small")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Small", out.stdout)
        self.srv.shutdown(); self.srv.server_close()                 # connection gone
        dump = run("--offline", "--dump", self.base + "/small")
        self.assertEqual(dump.returncode, 0, dump.stderr)
        self.assertIn("hello offline world", dump.stdout)


if __name__ == "__main__":
    unittest.main()
