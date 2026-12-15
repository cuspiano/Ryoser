"""Unit tests: translator, key parser, screen diff, store, downloader."""
import os, sys, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from vt import VT
from ryoser import downloads, web
from ryoser.engine import Translator
from ryoser.store import Store
from ryoser.term import KeyParser, Screen


class TranslatorTests(unittest.TestCase):
    ROWS, COLS, TOP, PROWS = 12, 40, 3, 9

    def run_stream(self, chunks):
        tr = Translator(self.TOP, self.PROWS)
        vt = VT(self.ROWS, self.COLS)
        for r in (0, 1, self.ROWS - 1):
            vt.grid[r] = list(f"CHROME-{r}".ljust(self.COLS))
        vt.feed(tr.activate_seq().decode())
        for c in chunks:
            vt.feed(tr.feed(c).decode("latin1"))
        return vt, tr

    STREAM = (b"\x1b[?1049h\x1b[?6l\x1b[2J\x1b[H\x1b[1;1HTOP\x1b[9;1HBOTTOM\x1b]2;My Title\x07"
              b"\x1b[?1000h\x1b[?1006h\x1b[?25l\x1b[2;5H\x1b[38;2;1;2;3mX\x1b[0m")

    def test_child_addressing_is_pinned_to_region(self):
        vt, tr = self.run_stream([self.STREAM])
        lines = vt.lines()
        self.assertEqual(lines[2], "TOP")                 # child row 1 → screen row 3
        self.assertEqual(lines[3], "    X")
        self.assertEqual(lines[10], "BOTTOM")             # child row 9 → screen row 11
        self.assertEqual([lines[r] for r in (0, 1, 11)], ["CHROME-0", "CHROME-1", "CHROME-11"])

    def test_state_captured(self):
        _, tr = self.run_stream([self.STREAM])
        self.assertEqual(tr.title, "My Title")
        self.assertEqual(sorted(tr.mouse), [1000, 1006])
        self.assertTrue(tr.wants_mouse())
        self.assertFalse(tr.cursor_visible)

    def test_chunk_boundaries_do_not_matter(self):
        whole, _ = self.run_stream([self.STREAM])
        split, _ = self.run_stream([self.STREAM[i:i + 1] for i in range(len(self.STREAM))])
        self.assertEqual(whole.lines(), split.lines())

    def test_escapes_that_would_leave_the_region_are_neutralised(self):
        vt, _ = self.run_stream([b"\x1b[1;1Hone\x1b[r\x1b[9;1H\n\n\nscrolled", b"\x1b[2J",
                                 b"\x1b[3;1Hx\x1bc\x1b[!p\x1b[?1049l\x1b[8;50;200t"])
        self.assertEqual([vt.lines()[r] for r in (0, 1, 11)], ["CHROME-0", "CHROME-1", "CHROME-11"])

    def test_child_margins_are_offset(self):
        vt, _ = self.run_stream([b"\x1b[2;4r\x1b[4;1Habc\n\n"])      # child scroll region rows 2-4
        self.assertEqual(vt.lines()[0], "CHROME-0")
        self.assertEqual(vt.top, self.TOP - 1 + 1)                   # = screen row 4 (0-based 3)


class KeyTests(unittest.TestCase):
    def names(self, data):
        return [k.name for k in KeyParser().feed(data)]

    def test_basic(self):
        self.assertEqual(self.names(b"a\x1b[A\x1bx\x1b[1;3C\r\x1b[Z\x00\x1c"),
                         ["a", "Up", "M-x", "M-Right", "Enter", "BTab", "C-Space", "C-\\"])

    def test_paste_mouse_and_utf8(self):
        keys = KeyParser().feed(b"\x1b[200~h\xc3\xa9llo\x1b[201~\x1b[<0;5;7M\xe6\x97\xa5")
        self.assertEqual([k.name for k in keys], ["Paste", "Mouse", "日"])
        self.assertEqual(keys[0].text, "héllo")
        self.assertEqual(keys[1].mouse, (0, 5, 7, True))

    def test_split_reads(self):
        p = KeyParser()
        self.assertEqual([k.name for k in p.feed(b"\x1b[")], [])
        self.assertEqual([k.name for k in p.feed(b"B")], ["Down"])
        self.assertEqual([k.name for k in p.feed("é".encode()[:1])], [])
        self.assertEqual([k.name for k in p.feed("é".encode()[1:])], ["é"])


class ScreenTests(unittest.TestCase):
    def test_only_changed_rows_are_emitted_and_owned_rows_skipped(self):
        s = Screen(); s.resize(4, 10); s.begin(); s.put(0, 0, "hello", 1); s.put(2, 0, "日本", 1)
        first = s.render()
        self.assertIn("hello", first); self.assertIn("日本", first)
        s.begin(); s.put(0, 0, "hello", 1); s.put(2, 0, "日本", 1)
        self.assertEqual(s.render(), "")
        s.owned = {1, 2}; s.begin(); s.put(0, 0, "bye", 1)
        out = s.render()
        self.assertIn("bye", out); self.assertNotIn("\x1b[3;1H", out)   # row 2 (owned) never touched


class StoreTests(unittest.TestCase):
    def test_history_suggest_bookmarks_settings(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d))
            st.add_visit("https://a.test/x", "Alpha page", "reader")
            st.add_visit("https://a.test/x", "", "carbonyl")
            st.add_visit("https://b.test/", "Beta", "reader")
            self.assertEqual(st.recent()[0]["url"], "https://b.test/")
            a = [r for r in st.recent() if r["url"] == "https://a.test/x"][0]
            self.assertEqual((a["visits"], a["title"], a["engine"]), (2, "Alpha page", "carbonyl"))
            self.assertEqual([r["url"] for r in st.suggest("alp")], ["https://a.test/x"])
            self.assertTrue(st.toggle_bookmark("https://a.test/x", "Alpha")); self.assertTrue(st.is_bookmarked("https://a.test/x"))
            self.assertFalse(st.toggle_bookmark("https://a.test/x"))
            st.delete_history("https://b.test/"); self.assertEqual(len(st.recent()), 1)
            st.set_setting("engine", "browsh"); self.assertEqual(st.setting("engine"), "browsh")
            st.close()
            self.assertEqual(Store(Path(d)).setting("engine"), "browsh")          # persisted

    def test_active_downloads_marked_interrupted_after_crash(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d)); i = st.add_download("u", "n", "p"); st.close()
            self.assertEqual(Store(Path(d)).download(i)["status"], "interrupted")


class DLHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    DATA = bytes(range(256)) * 2000

    def log_message(self, *a): pass

    def do_GET(self):
        rng = self.headers.get("Range")
        start = int(rng.split("=")[1].split("-")[0]) if rng else 0
        body = self.DATA[start:]
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(body)))
        if rng: self.send_header("Content-Range", f"bytes {start}-{len(self.DATA) - 1}/{len(self.DATA)}")
        self.end_headers(); self.wfile.write(body)


class DownloadTests(unittest.TestCase):
    def test_names(self):
        h = {"Content-Disposition": 'attachment; filename="../../etc/pass wd.txt"'}
        self.assertEqual(downloads.pick_name(h, "http://x/y", "text/plain"), "pass wd.txt")
        self.assertEqual(downloads.pick_name({}, "http://x/a%20b.tar.gz?x=1", "application/gzip"), "a b.tar.gz")
        self.assertTrue(downloads.pick_name({}, "http://x/", "application/zip").endswith(".zip"))
        self.assertEqual(downloads.sanitize_name("  ..hidden<>"), "hidden__")

    def test_download_unique_names_and_resume(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), DLHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/f.zip"
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d) / "home"); st.set_setting("downloads_dir", str(Path(d) / "dl"))
            dm = downloads.DownloadManager(st)
            dm.start_url(url); dm.start_url(url)
            for _ in range(100):
                if dm.active_count() == 0 and len(st.downloads()) == 2 and all(x["status"] == "done" for x in st.downloads()): break
                time.sleep(0.05)
            names = sorted(p.name for p in (Path(d) / "dl").iterdir())
            self.assertEqual(len(names), 2); self.assertEqual(names[0].count("("), 0 if "(" not in names[0] else 1)
            for p in (Path(d) / "dl").iterdir():
                self.assertEqual(p.read_bytes(), DLHandler.DATA)
            # resume: leave a truncated .part, retry the interrupted record
            part_path = Path(d) / "dl" / "resume.zip"
            rec = st.add_download(url, "resume.zip", str(part_path), len(DLHandler.DATA))
            Path(str(part_path) + ".part").write_bytes(DLHandler.DATA[:1000])
            st.update_download(rec, status="interrupted")
            self.assertTrue(dm.retry(rec))
            for _ in range(100):
                if st.download(rec)["status"] == "done": break
                time.sleep(0.05)
            self.assertEqual(part_path.read_bytes(), DLHandler.DATA)
            st.close()
        srv.shutdown()


if __name__ == "__main__":
    unittest.main()
