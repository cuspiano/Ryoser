"""Cookies, forms, hints, session restore, undo-close, save-text, view-source and the AI assistant."""
import json, os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ryoser import ai, web
from harness import Session

FILLER = "Filler text so that the main content is clearly the bulk of this page, as on a real article. " * 4
INDEX = (b"""<html><head><title>Features</title></head><body><nav><a href="/nav-only">NAVTEXT</a></nav><main>
<h1>Features page</h1><p>""" + FILLER.encode() + b"""</p><p>needle phrase here. <a href="/one">first link</a> and <a href="/two">second link</a>.</p>
<form action="/search" method="get"><input type="search" name="q"><input type="submit" value="Go"></form>
</main><footer>FOOTERTEXT</footer></body></html>""")
LOGIN = b"""<html><head><title>Login</title></head><body><main><h1>Sign in</h1>
<form action="/session" method="post"><input type="hidden" name="csrf" value="t0k">
User <input name="user"> Pass <input type="password" name="pw"> <input type="submit" value="Sign in"></form></main></body></html>"""


def page(title, body):
    return f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1><p>{body}</p></main></body></html>".encode()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    log = []

    def log_message(self, *a): pass

    def send(self, code, body, ctype="text/html; charset=utf-8", extra=()):
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra: self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)

    def user(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "sid" and v.startswith("user:"):
                return v[5:]

    def do_GET(self):
        u = urlsplit(self.path)
        H.log.append(("GET", self.path))
        if u.path == "/": self.send(200, INDEX)
        elif u.path == "/login": self.send(200, LOGIN)
        elif u.path == "/search": self.send(200, page("Results", "Results for: " + parse_qs(u.query).get("q", [""])[0]))
        elif u.path == "/account":
            who = self.user()
            self.send(200, page("Account", f"Welcome {who}" if who else "Please log in"))
        else: self.send(200, page("Page " + u.path, "plain page " + u.path))

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        H.log.append(("POST", self.path, raw))
        if self.path == "/session":
            form = parse_qs(raw.decode())
            if form.get("csrf") == ["t0k"] and form.get("pw") == ["secret"]:
                self.send(303, b"", extra=[("Location", "/account"), ("Set-Cookie", f"sid=user:{form['user'][0]}; Max-Age=3600; Path=/")])
            else:
                self.send(200, page("Denied", "bad credentials"))
        elif self.path == "/v1/messages":                      # Anthropic-style API
            body = json.loads(raw)
            if self.headers.get("x-api-key") != "goodkey":
                self.send(401, json.dumps({"error": {"message": "invalid x-api-key goodkey-leak?"}}).encode(), "application/json"); return
            first = body["messages"][0]["content"]
            text = (f"FAKE-ANSWER msgs={len(body['messages'])} model={body['model']} nav={'NAVTEXT' in first} "
                    f"foot={'FOOTERTEXT' in first} needle={'needle phrase' in first} sys={'Persian' in body.get('system', '')} "
                    f"q={body['messages'][-1]['content'][-30:]!r}")
            if body.get("stream"):
                midpoint = max(1, len(text) // 2)
                events = [
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text[:midpoint]}},
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text[midpoint:]}},
                    {"type": "message_stop"},
                ]
                payload = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()
                self.send(200, payload, "text/event-stream")
            else:
                self.send(200, json.dumps({"content": [{"type": "text", "text": text}]}).encode(), "application/json")
        elif self.path == "/v1/chat/completions":              # OpenAI-style API
            body = json.loads(raw)
            if self.headers.get("Authorization") != "Bearer goodkey":
                self.send(401, b'{"error":{"message":"nope"}}', "application/json"); return
            text = f"OPENAI-ANSWER roles={[m['role'] for m in body['messages']]}"
            if body.get("stream"):
                midpoint = max(1, len(text) // 2)
                events = [
                    {"choices": [{"delta": {"content": text[:midpoint]}}]},
                    {"choices": [{"delta": {"content": text[midpoint:]}}]},
                ]
                payload = "".join("data: " + json.dumps(event) + "\n\n" for event in events) + "data: [DONE]\n\n"
                self.send(200, payload.encode(), "text/event-stream")
            else:
                self.send(200, json.dumps({"choices": [{"message": {"content": text}}]}).encode(), "application/json")
        else: self.send(404, b"no")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.addr = f"127.0.0.1:{cls.srv.server_address[1]}"
        cls.base = "http://" + cls.addr

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()


class CookieAndFormTests(Base):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        web.CACHE_DIR = Path(self.tmp.name) / "cache"
        web.DATA_DIR = Path(self.tmp.name)
        web.CONFIG.update(cookies="persistent", offline=False, retries=0, page_cache=True)
        web.JAR.clear(); web.POOL.idle.clear(); H.log.clear()

    def tearDown(self):
        web.CONFIG["cookies"] = "persistent"; web.JAR.clear(); self.tmp.cleanup()

    def text(self, doc):
        return " ".join(r.text for b in doc.blocks for r in b.runs)

    def login(self):
        return web.fetch_document(self.base + "/session", method="POST", data=b"csrf=t0k&user=bob&pw=secret")

    def test_post_login_redirect_sets_cookie_and_stays_logged_in(self):
        doc = self.login()
        self.assertIn("Welcome bob", self.text(doc))                    # 303 → GET /account with the new cookie
        self.assertEqual([e[0] for e in H.log], ["POST", "GET"])
        self.assertIn("Welcome bob", self.text(web.fetch_document(self.base + "/account", force=True)))

    def test_cookies_persist_across_restart_and_clear(self):
        self.login()
        web.cookies_save(force=True)
        self.assertEqual(oct(os.stat(web.cookies_path()).st_mode & 0o777), "0o600")
        web.JAR.clear(); web.cookies_load()                              # "restart"
        self.assertIn("Welcome bob", self.text(web.fetch_document(self.base + "/account", force=True)))
        self.assertEqual(web.cookies_clear(), 1)
        self.assertIn("Please log in", self.text(web.fetch_document(self.base + "/account", force=True)))

    def test_cookies_off_never_logs_in(self):
        web.CONFIG["cookies"] = "off"
        self.assertIn("Please log in", self.text(self.login()))
        self.assertEqual(len(web.JAR), 0)

    def test_post_is_never_cached_or_replayed(self):
        self.login(); self.login()
        self.assertEqual([e[0] for e in H.log].count("POST"), 2)

    def test_form_request_building(self):
        doc = web._document_from_bytes("http://x.test/p", LOGIN, "text/html", "utf-8", "200", False)
        form = doc.forms[0]
        form.fields[1].value, form.fields[2].value = "bob", "secret"
        sub = [f for f in form.fields if f.kind == "submit"][0]
        method, url, body, ctype = web.build_form_request(form, "http://x.test/p", sub)
        self.assertEqual((method, url), ("POST", "http://x.test/session"))
        self.assertEqual(parse_qs(body.decode()), {"csrf": ["t0k"], "user": ["bob"], "pw": ["secret"]})
        form.enctype = "multipart/form-data"
        _m, _u, body, ctype = web.build_form_request(form, "http://x.test/p", sub)
        self.assertTrue(ctype.startswith("multipart/form-data; boundary=")); self.assertIn(b'name="user"', body)
        idx = web._document_from_bytes("http://x.test/", INDEX, "text/html", "utf-8", "200", False).forms[0]
        self.assertEqual(web.build_form_request(idx, "http://x.test/", None)[1], "http://x.test/search?q=")


class AIUnitTests(Base):
    def cfg(self, **kw):
        return dict({"provider": "anthropic", "api_key": "goodkey", "base_url": self.base, "model": "test-model"}, **kw)

    def doc(self):
        return web._document_from_bytes("http://x.test/", INDEX, "text/html", "utf-8", "200", False)

    def test_settings_validation(self):
        with self.assertRaises(ai.AIError): ai.settings({"provider": "nope", "api_key": "k"})
        with self.assertRaises(ai.AIError) as c: ai.settings({"provider": "anthropic"})
        self.assertIn("API key", str(c.exception))
        with self.assertRaises(ai.AIError) as c: ai.settings({"provider": "openai", "api_key": "k"})
        self.assertIn("model", str(c.exception))
        ai.settings({"provider": "openai", "base_url": "http://localhost:11434/v1", "model": "llama"})   # local needs no key

    def test_page_text_is_compact_and_focused(self):
        text = ai.page_text(self.doc(), True, 5000)
        self.assertIn("needle phrase", text); self.assertIn("## Features page", text)
        self.assertNotIn("NAVTEXT", text); self.assertNotIn("FOOTERTEXT", text); self.assertNotIn("[1]", text)
        self.assertIn("NAVTEXT", ai.page_text(self.doc(), False, 5000))
        cut = ai.page_text(self.doc(), False, 60)
        self.assertIn("more characters not sent", cut); self.assertLess(len(cut), 140)

    def test_anthropic_and_openai_round_trips(self):
        text, sent, recv = ai.ask(self.cfg(language="fa"), [{"role": "user", "content": "hello needle phrase"}], ai.system_prompt("fa"))
        self.assertIn("FAKE-ANSWER msgs=1 model=test-model", text); self.assertIn("sys=True", text)
        self.assertGreater(sent, 50); self.assertGreater(recv, 50)
        # openai route lives at /v1/chat/completions
        cfg = {"provider": "openai", "api_key": "goodkey", "base_url": self.base + "/v1", "model": "m"}
        text, *_ = ai.ask(cfg, [{"role": "user", "content": "hi"}], "be brief")
        self.assertEqual(text, "OPENAI-ANSWER roles=['system', 'user']")

    def test_anthropic_and_openai_sse_streaming(self):
        deltas = []
        text, sent, received = ai.ask_stream(
            self.cfg(), [{"role": "user", "content": "stream this"}], on_delta=deltas.append
        )
        self.assertIn("FAKE-ANSWER", text)
        self.assertEqual("".join(deltas), text)
        self.assertGreater(sent, 50); self.assertGreater(received, 50)

        cfg = {"provider": "openai", "api_key": "goodkey", "base_url": self.base + "/v1", "model": "m"}
        deltas.clear()
        text, *_ = ai.ask_stream(cfg, [{"role": "user", "content": "stream this"}], on_delta=deltas.append)
        self.assertIn("OPENAI-ANSWER", text)
        self.assertEqual("".join(deltas), text)

    def test_errors_are_readable_and_never_leak_the_key(self):
        with self.assertRaises(ai.AIError) as c:
            ai.ask(self.cfg(api_key="goodkey-leak?"), [{"role": "user", "content": "x"}])
        msg = str(c.exception)
        self.assertIn("HTTP 401", msg); self.assertIn("rejected", msg); self.assertNotIn("goodkey-leak?", msg)
        with self.assertRaises(ai.AIError) as c:
            ai.ask(self.cfg(base_url="http://127.0.0.1:1"), [{"role": "user", "content": "x"}])
        self.assertIn("Could not reach", str(c.exception))


class ShellFeatureTests(Base):
    def setUp(self):
        self.s = None
        self.cfg = tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False)
        self.cfg.write(f'''
          ryoser.ai.provider = "anthropic"; ryoser.ai.api_key = "goodkey"; ryoser.ai.base_url = "{self.base}"
          ryoser.ai.model = "test-model"; ryoser.ai.language = "fa"
        '''); self.cfg.close()
        H.log.clear()

    def tearDown(self):
        if self.s: self.s.close()
        os.unlink(self.cfg.name)

    def start(self, **kw):
        self.s = Session(env={"RYOSER_CONFIG": self.cfg.name}, **kw)
        return self.s

    def goto(self, path):
        self.s.send(b"\x1bl"); self.s.send(f"{self.addr}{path}\r".encode(), 1.5)

    def text(self):
        return "\n".join(self.s.screen())

    def test_hints_open_links_and_new_tabs(self):
        s = self.start(); self.goto("/")
        s.send(b"f", 0.4)
        self.assertIn("HINTS", s.screen()[23])
        self.assertIn("airst link", self.text())                          # hint label "a" drawn over the link's first letter
        s.send(b"a", 1.2)                                               # open "first link"
        self.assertIn("Page /one", s.screen()[0])
        s.send(b"b", 0.8); s.send(b"f", 0.4); s.send(b"S", 1.2)         # capital = new tab
        self.assertIn("2 R", s.screen()[0]); self.assertIn("Page /two", s.screen()[0])

    def test_search_form_via_hints(self):
        s = self.start(); self.goto("/")
        s.send(b"f", 0.4); s.send(b"d", 0.5)                            # the search box
        self.assertIn("Q", s.screen()[1])
        s.send(b"needles\r", 1.5)                                       # one text field → submits straight away
        self.assertIn("Results for: needles", self.text())
        self.assertIn("/search?q=needles", [e[1] for e in H.log if e[0] == "GET"][-1])

    def test_login_with_cookie_and_masked_password(self):
        s = self.start(); self.goto("/login")
        s.send(b"f"); s.send(b"a", 0.5); s.send(b"bob\r", 0.5)         # user
        s.send(b"f"); s.send(b"s", 0.5); s.send(b"secret", 0.5)        # password prompt
        self.assertNotIn("secret", self.text()); self.assertIn("••••••", s.screen()[1])
        s.send(b"\r", 0.5)
        s.send(b"f"); s.send(b"d", 1.8)                                 # "Sign in" button → POST → 303 → account
        self.assertIn("Welcome bob", self.text())
        post = [e for e in H.log if e[0] == "POST"][0]
        self.assertIn(b"csrf=t0k", post[2]); self.assertIn(b"user=bob", post[2])
        s.send(b"\x1bt"); s.send(f"{self.addr}/account\r".encode(), 1.5)  # a new tab shares the session
        self.assertIn("Welcome bob", self.text())

    def test_undo_close_tab_and_session_restore(self):
        keep = tempfile.TemporaryDirectory()
        s = self.start(tmpdir=keep.name); self.goto("/one")
        s.send(b"\x1bt"); s.send(f"{self.addr}/two\r".encode(), 1.5)
        s.send(b"\x1bw", 0.6)                                           # close tab 2
        self.assertNotIn("2 R", s.screen()[0])
        s.send(b"\x1bu", 1.5)                                           # undo
        self.assertIn("Page /two", s.screen()[0])
        s.send(b"\x1bq", 1.5)                                           # quit; the session is saved on the way out
        s.close(); self.s = None
        s2 = Session(env={"RYOSER_CONFIG": self.cfg.name}, tmpdir=keep.name); self.s = s2
        s2.wait(1.5)
        scr = s2.screen()
        self.assertIn("1 R", scr[0]); self.assertIn("2 R", scr[0])      # both tabs are back
        self.assertIn("plain page /two", "\n".join(scr))                # the active one loaded; the other waits
        s2.send(b"\x1b1", 1.5)
        self.assertIn("plain page /one", "\n".join(s2.screen()))        # …until you visit it

    def test_save_text_and_view_source(self):
        s = self.start(); self.goto("/")
        s.send(b"\x1bx"); s.send(b"save-text"); s.send(b"\r", 1.0)
        files = list((Path(s.tmp.name) / "dl").glob("*.txt"))
        self.assertEqual(len(files), 1)
        body = files[0].read_text()
        self.assertIn("Features page", body); self.assertIn("needle phrase", body); self.assertNotIn("NAVTEXT", body)
        s.send(b"\x1bx"); s.send(b"view-source"); s.send(b"\r", 1.0)
        self.assertIn("<html>", self.text()); self.assertIn("<nav>", self.text())

    def test_ai_ask_follow_up_summarize_and_errors(self):
        s = self.start(); self.goto("/")
        s.send(b"\x1bi", 0.5)                                           # M-i
        self.assertIn("ASK AI", s.screen()[1])
        s.send(b"what is the needle?\r", 0.5)
        self.assertIn("Send this page's text", s.screen()[1])           # privacy confirmation, once per session
        s.send(b"y", 2.0)
        text = self.text()
        self.assertIn("AI · Features", s.screen()[0] + text)
        self.assertIn("what is the needle?", text)
        flat = " ".join(text.split())                                      # the answer wraps across lines
        for piece in ("msgs=1", "model=test-model", "nav=False", "foot=False", "needle=True", "sys=True"):
            self.assertIn(piece, flat)                                     # focused page text, language instruction sent
        s.send(b"a", 0.5); s.send(b"and then?\r", 2.0)                  # follow-up keeps the conversation
        self.assertIn("msgs=3", " ".join(self.text().split()))
        s.send(b"\x1bI", 2.0)                                           # M-I summarize
        self.assertIn("Summarize this page", self.text()); self.assertIn("msgs=5", " ".join(self.text().split()))
        s.send(b"\x1bp", 0.5)                                           # back to the page tab; asking again reuses the AI tab
        self.assertIn("Features page", self.text())

    def test_ai_not_configured_explains(self):
        self.cfg_empty = tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False); self.cfg_empty.close()
        s = Session(env={"RYOSER_CONFIG": self.cfg_empty.name}); self.s = s
        s.send(b"\x1bi", 0.6)
        self.assertIn("No API key", s.screen()[23])
        os.unlink(self.cfg_empty.name)


if __name__ == "__main__":
    unittest.main()
