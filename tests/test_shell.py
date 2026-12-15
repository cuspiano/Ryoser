"""End-to-end: the real shell in a pty, a fake engine standing in for Carbonyl, an in-process web server."""
import fcntl, os, struct, sys, termios, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from harness import Session

BIN = bytes(range(256)) * 400          # 102400 bytes
PAGE = b"""<html><head><title>Server Page</title></head><body><main><h1>Hello</h1>
<p>Go <a href="/file.bin">download the file</a> or <a href="/two">page two</a>.</p></main></body></html>"""


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/file.bin":
            body, ctype, extra = BIN, "application/octet-stream", [("Content-Disposition", 'attachment; filename="my data.bin"')]
        else:
            body, ctype, extra = PAGE, "text/html; charset=utf-8", []
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


class ShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.s = Session()

    def tearDown(self):
        self.s.close()

    def open_engine_tab(self, path="/"):
        self.s.send(b"\x1bl")                       # M-l
        self.s.send(b"\x1be")                       # M-e → carbonyl (fake)
        self.s.send(f"{self.base}{path}\r".encode(), 0.6)
        if "full browser" in "".join(self.s.screen()) or "images and styles" in "".join(self.s.screen()):
            self.s.send(b"y", 1.5)                                   # accept the heavy-engine warning
        else:
            self.s.wait(1.0)

    def test_chrome_and_engine_region(self):
        self.open_engine_tab()
        scr = self.s.screen()
        self.assertIn("RYOSER", scr[0])
        self.assertIn("1 C Fake Page Title", scr[0])                  # engine title (OSC 2) lands on the tab
        self.assertIn(self.base, scr[1])
        self.assertIn("CARBONYL", scr[1])
        self.assertTrue(scr[2].startswith("FAKE-ENGINE TOP 80x21"))   # engine row 1 sits under the omnibox
        self.assertEqual(scr[22], "FAKE-ENGINE BOTTOM")               # engine last row sits above the status line
        self.assertNotIn("FAKE", scr[23])
        self.assertNotIn("FAKE", scr[0] + scr[1])

    def test_keys_forwarded_but_chords_are_ours(self):
        self.open_engine_tab()
        self.s.send(b"abc", 0.5)
        self.assertIn("KEYS:abc", self.s.screen()[4])
        self.s.send(b"\x1bt", 0.5)                                    # M-t: new tab prompt, not forwarded
        self.assertIn("GO", self.s.screen()[1])
        self.s.send(b"\x1b", 0.4)                                     # Esc cancels the prompt
        self.assertNotIn("KEYS:abc\x1b", "".join(self.s.screen()))

    def test_tab_switching_restores_engine(self):
        self.open_engine_tab()
        self.s.send(b"\x1bt")                                         # new tab
        self.s.send(b"\x1b", 0.3)
        scr = self.s.screen()
        self.assertIn("2 R", scr[0])
        self.assertIn("START", "".join(scr))                          # home page of tab 2
        self.assertNotIn("FAKE-ENGINE", "".join(scr))                 # engine content fully gone
        self.s.send(b"\x1b1", 1.0)                                    # M-1 back to the engine tab
        scr = self.s.screen()
        self.assertTrue(scr[2].startswith("FAKE-ENGINE TOP"), scr[2])
        self.assertEqual(scr[22], "FAKE-ENGINE BOTTOM")
        self.assertIn("RYOSER", scr[0])

    def test_resize_reaches_engine(self):
        self.open_engine_tab()
        fcntl.ioctl(self.s.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        self.s.vt.__init__(30, 100)                                   # the emulated terminal resizes too
        self.s.send(b"", 1.5)
        scr = self.s.screen()
        self.assertTrue(scr[2].startswith("FAKE-ENGINE TOP 100x27"), scr[2])
        self.assertEqual(scr[28], "FAKE-ENGINE BOTTOM")
        self.assertIn("RYOSER", scr[0])

    def test_reader_history_and_downloads_page(self):
        self.s.send(b"\x1bl")
        self.s.send(f"{self.base}/\r".encode(), 1.5)
        scr = self.s.screen()
        self.assertIn("1 R Server Page", scr[0])
        self.assertIn("Hello", "".join(scr))
        self.open_engine_tab("/two")                                  # engine navigation is recorded too
        self.s.send(b"\x1bh", 1.0)                                    # M-h
        text = "\n".join(self.s.screen())
        self.assertIn("HISTORY", text)
        self.assertIn("Server Page", text)                            # reader entry with title
        self.assertIn("C  ", text)                                    # engine badge on the carbonyl entry
        self.assertIn("/two", text)

    def test_download_goes_to_downloads_dir(self):
        self.s.send(b"\x1bl")
        self.s.send(f"{self.base}/file.bin\r".encode(), 2.0)
        dl = Path(self.s.tmp.name) / "dl"
        files = sorted(p.name for p in dl.iterdir()) if dl.exists() else []
        self.assertEqual(files, ["my data.bin"])
        self.assertEqual((dl / "my data.bin").read_bytes(), BIN)
        self.s.send(b"\x1bd", 1.0)                                    # M-d
        text = "\n".join(self.s.screen())
        self.assertIn("DOWNLOADS", text)
        self.assertIn("my data.bin", text)
        self.assertIn("✓", text)

    def test_palette_runs_commands(self):
        self.s.send(b"\x1bx")                                         # M-x
        self.s.send(b"histo", 0.4)
        self.assertIn("history", "\n".join(self.s.screen()))          # candidate list
        self.s.send(b"\r", 0.8)
        self.assertIn("HISTORY", "\n".join(self.s.screen()))

    def test_leader_key_fallback(self):
        self.s.send(b"\x1c", 0.3)                                     # Ctrl+\
        self.assertIn("Leader", "\n".join(self.s.screen()))
        self.s.send(b"x", 0.5)                                        # leader + x = palette
        self.assertIn("RUN", self.s.screen()[1])

    def test_engine_exit_closes_tab(self):
        self.s.send(b"\x1bt"); self.s.send(b"\x1b", 0.3)              # a second tab so closing is possible
        self.s.send(b"\x1bl"); self.s.send(b"\x1be"); self.s.send(f"{self.base}/\r".encode(), 0.6)
        self.s.send(b"y", 1.5)
        self.assertIn("2 C", self.s.screen()[0])
        self.s.send(b"Q", 1.2)                                        # fake engine quits on 'Q'
        scr = self.s.screen()
        self.assertNotIn("2 C", scr[0])
        self.assertIn("1 R", scr[0])

    def test_reader_keys_follow_link_download_and_back_is_free(self):
        self.s.send(b"\x1bl"); self.s.send(f"{self.base}/\r".encode(), 1.5)
        self.s.send(b"]", 0.4)                                        # select first link
        self.assertIn("download the file", self.s.screen()[23])
        self.s.send(b"\r", 1.5)                                       # Enter → binary → download, page stays
        self.assertIn("Hello", "".join(self.s.screen()))
        self.assertTrue((Path(self.s.tmp.name) / "dl" / "my data.bin").exists())
        self.s.send(b"2", 1.2)                                        # link 2 = page two
        self.s.send(b"b", 0.6)                                        # back: from memory, zero bytes
        self.assertIn("0 bytes", self.s.screen()[23])

    def test_missing_engine_is_reported_not_fatal(self):
        self.s.send(b"\x1bl"); self.s.send(b"\x1be"); self.s.send(b"\x1be")   # reader → carbonyl → browsh
        self.s.send(f"{self.base}/\r".encode(), 0.8)
        self.assertIn("browsh not found", self.s.screen()[23])
        self.assertIn("1 R", self.s.screen()[0])

    def test_heavy_engine_warning_and_decline(self):
        self.s.send(b"\x1bl"); self.s.send(b"\x1be"); self.s.send(f"{self.base}/\r".encode(), 0.8)
        self.assertIn("far more data", self.s.screen()[1])
        self.s.send(b"n", 0.6)                                        # declined: still a plain reader tab
        self.assertIn("1 R", self.s.screen()[0])
        self.assertNotIn("FAKE-ENGINE", "".join(self.s.screen()))

    def test_offline_mode_save_and_saved_page(self):
        self.s.send(b"\x1bl"); self.s.send(f"{self.base}/\r".encode(), 1.5)
        self.s.send(b"\x1bs", 0.6)                                    # M-s save for offline
        self.assertIn("Saved for offline", self.s.screen()[23])
        self.s.send(b"\x1bo", 0.5)                                    # M-o offline
        self.assertIn("OFFLINE", self.s.screen()[0])
        self.s.send(b"r", 1.0)                                        # reload while offline → saved copy, no network
        self.assertIn("OFFLINE", self.s.screen()[1] + self.s.screen()[23])
        self.s.send(b"\x1bv", 0.8)                                    # M-v saved page
        text = "\n".join(self.s.screen())
        self.assertIn("SAVED FOR OFFLINE", text)
        self.assertIn("Server Page", text)
        self.s.send(b"\x1bl"); self.s.send(f"{self.base}/never-saved\r".encode(), 1.0)   # unsaved URL still resolves via cache key? it must not hit network
        # a page that was never fetched can't be opened offline
        self.s.send(b"\x1bl"); self.s.send(b"127.0.0.1:1/other\r", 1.0)
        self.assertIn("isn't saved", "\n".join(self.s.screen()))


if __name__ == "__main__":
    unittest.main()
