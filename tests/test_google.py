"""Google OAuth (PKCE, loopback, refresh, revoke) and Gmail / Drive / Calendar pages against a fake Google."""
import base64, hashlib, json, os, sys, tempfile, threading, unittest, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ryoser import google as gmod, web

b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
PDF = bytes(range(256)) * 50
PLAIN = "Hello team,\nSee https://example.org/report for details.\n\nThanks"
HTML_MAIL = '<html><body><p>Buy <a href="https://shop.example/x?utm_source=m">now</a></p><img src="https://track.example/p.gif"></body></html>'


class G(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state = {}

    def log_message(self, *a): pass

    def reply(self, code, obj=None, raw=None, ctype="application/json", extra=()):
        body = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        for k, v in extra: self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)

    def authed(self):
        auth = self.headers.get("Authorization", "")
        st = G.state
        if auth == "Bearer AT1" and st.get("expire_at1"):
            st["expire_at1"] = False; st["rejected"] = st.get("rejected", 0) + 1
            self.reply(401, {"error": {"message": "expired"}}); return False
        if auth not in ("Bearer AT1", "Bearer AT2"):
            self.reply(401, {"error": {"message": "bad token"}}); return False
        return True

    def do_GET(self):
        u = urlsplit(self.path); q = parse_qs(u.query); st = G.state
        st.setdefault("queries", []).append(self.path)
        if u.path == "/auth":
            assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"], q
            scopes = q["scope"][0]
            assert "gmail.readonly" in scopes and "email" in scopes and "openid" in scopes, scopes
            code = "CODE" + str(len(st.setdefault("codes", {})))
            st["codes"][code] = q["code_challenge"][0]
            st["last_scope"] = scopes
            return self.reply(302, raw=b"", extra=[("Location", f"{q['redirect_uri'][0]}?code={code}&state={q['state'][0]}")])
        if not self.authed(): return
        p = u.path
        if p == "/gmail/users/me/messages":
            return self.reply(200, {"messages": [{"id": "m1"}, {"id": "m2"}], "nextPageToken": "p2"})
        if p.startswith("/gmail/users/me/messages/"):
            mid = p.rsplit("/", 1)[1]
            hdrs = [{"name": "From", "value": "Alice <alice@example.com>"},
                    {"name": "Subject", "value": "=?UTF-8?B?c2zDoW0gw6lt?=" if mid == "m1" else "Weekly report"},
                    {"name": "Date", "value": "Tue, 10 Nov 2026 09:15:00 +0000"}, {"name": "To", "value": "me@example.com"}]
            if q.get("format") == ["metadata"]:
                return self.reply(200, {"id": mid, "snippet": "snippet of " + mid, "labelIds": ["UNREAD"] if mid == "m1" else [], "payload": {"headers": hdrs}})
            if mid == "m1":
                parts = [{"mimeType": "text/plain", "body": {"data": b64(PLAIN.encode())}, "headers": []},
                         {"mimeType": "application/pdf", "filename": "report.pdf", "body": {"size": 12345, "attachmentId": "a1"}}]
                return self.reply(200, {"id": mid, "payload": {"mimeType": "multipart/mixed", "headers": hdrs, "parts": parts}})
            return self.reply(200, {"id": mid, "payload": {"mimeType": "text/html", "headers": hdrs, "body": {"data": b64(HTML_MAIL.encode())}}})
        if p == "/drive/files":
            return self.reply(200, {"files": [
                {"id": "f1", "name": "Projects", "mimeType": "application/vnd.google-apps.folder", "modifiedTime": "2026-11-01T10:00:00Z"},
                {"id": "d1", "name": "Plan", "mimeType": "application/vnd.google-apps.document", "modifiedTime": "2026-11-02T10:00:00Z"},
                {"id": "p1", "name": "scan.pdf", "mimeType": "application/pdf", "size": str(len(PDF)), "modifiedTime": "2026-11-03T10:00:00Z"}]})
        if p == "/drive/files/d1/export":
            assert q["mimeType"] == ["text/plain"]
            return self.reply(200, raw=b"Goals for Q4\n\nShip the thing. See https://example.org/plan", ctype="text/plain")
        if p == "/drive/files/d1":
            return self.reply(200, {"id": "d1", "name": "Plan", "mimeType": "application/vnd.google-apps.document", "modifiedTime": "2026-11-02T10:00:00Z"})
        if p == "/drive/files/p1" and q.get("alt") == ["media"]:
            st["pdf_auth"] = self.headers.get("Authorization")
            return self.reply(200, raw=PDF, ctype="application/pdf")
        if p == "/drive/files/p1":
            return self.reply(200, {"id": "p1", "name": "scan.pdf", "mimeType": "application/pdf", "size": str(len(PDF)), "modifiedTime": "2026-11-03T10:00:00Z"})
        if p == "/cal/calendars/primary/events":
            return self.reply(200, {"items": [
                {"id": "e1", "summary": "Standup", "start": {"dateTime": "2030-01-02T09:00:00Z"}, "location": "Room 4"},
                {"id": "e2", "summary": "Holiday", "start": {"date": "2030-01-03"}}]})
        self.reply(404, {"error": {"message": "nope " + p}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); raw = self.rfile.read(n); st = G.state
        if self.path == "/token":
            f = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
            if f.get("client_secret") != "sec" or f.get("client_id") != "cid":
                return self.reply(401, {"error": "invalid_client"})
            if f["grant_type"] == "authorization_code":
                want = st.get("codes", {}).get(f["code"])
                if want is None or b64(hashlib.sha256(f["code_verifier"].encode()).digest()) != want:
                    return self.reply(400, {"error": "invalid_grant", "error_description": "PKCE verifier mismatch"})
                jwt = ".".join([b64(b"{}"), b64(json.dumps({"email": "me@example.com"}).encode()), "sig"])
                return self.reply(200, {"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3600, "id_token": jwt})
            if f["grant_type"] == "refresh_token" and f["refresh_token"] == "RT1":
                st["refreshes"] = st.get("refreshes", 0) + 1
                return self.reply(200, {"access_token": "AT2", "expires_in": 3600})
            return self.reply(400, {"error": "invalid_grant"})
        if self.path == "/revoke":
            st["revoked"] = parse_qs(raw.decode()).get("token")
            return self.reply(200, {})
        if self.path == "/v1/messages":                              # the AI endpoint, for the combined e2e
            body = json.loads(raw)
            first = body["messages"][0]["content"]
            return self.reply(200, {"content": [{"type": "text", "text": f"AI-SAW from={'Alice' in first} link={'example.org/report' in first}"}]})
        self.reply(404, {})


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), G)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.cfg = {"client_id": "cid", "client_secret": "sec", "auth_url": cls.base + "/auth", "token_url": cls.base + "/token",
                   "revoke_url": cls.base + "/revoke", "gmail_base": cls.base + "/gmail", "drive_base": cls.base + "/drive",
                   "calendar_base": cls.base + "/cal"}

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()


def text(doc):
    return "\n".join("".join(r.text for r in b.runs) for b in doc.blocks)


class GoogleUnitTests(Base):
    def setUp(self):
        G.state.clear()
        self.tmp = tempfile.TemporaryDirectory()
        web.POOL.idle.clear()
        self.g = gmod.Google(self.cfg, Path(self.tmp.name) / "google.json")

    def tearDown(self):
        self.tmp.cleanup()

    def sign_in(self):
        login = self.g.begin_login()
        threading.Thread(target=lambda: urllib.request.urlopen(login.url, timeout=10).read(), daemon=True).start()
        return self.g.finish_login(login)

    def test_login_pkce_loopback_and_token_storage(self):
        self.assertTrue(self.g.configured()); self.assertFalse(self.g.logged_in())
        self.assertEqual(self.sign_in(), "me@example.com")
        self.assertTrue(self.g.logged_in())
        self.assertEqual(oct(os.stat(self.g.token_path).st_mode & 0o777), "0o600")
        self.assertIn("gmail.readonly", G.state["last_scope"])

    def test_state_mismatch_and_manual_paste(self):
        login = self.g.begin_login()
        login.submit_manual(f"http://127.0.0.1:{login.port}/?code=X&state=WRONG")
        with self.assertRaises(gmod.GoogleError) as c: login.wait(1)
        self.assertIn("state mismatch", str(c.exception))
        login = self.g.begin_login()                                  # paste the redirect URL from another machine
        q = parse_qs(urlsplit(login.url).query)
        G.state.setdefault("codes", {})["PASTED"] = q["code_challenge"][0]
        login.submit_manual(f"http://127.0.0.1:{login.port}/?code=PASTED&state={login.state}")
        self.assertEqual(self.g.finish_login(login), "me@example.com")

    def test_unconfigured_is_explained(self):
        g = gmod.Google({}, Path(self.tmp.name) / "g.json")
        with self.assertRaises(gmod.GoogleError) as c: g.begin_login()
        self.assertIn("client_id", str(c.exception))
        self.assertIn("Not configured", text(gmod.hub_page(g)))

    def test_pages_gmail_drive_calendar(self):
        self.sign_in()
        inbox = gmod.page_for(self.g, "ryoser://gmail")
        t = text(inbox)
        self.assertIn("slám ém", t)                                          # RFC 2047 subject decoded
        self.assertIn("● ", t); self.assertIn("Alice", t); self.assertIn("Weekly report", t)
        self.assertIn("older messages", t)
        self.assertEqual([l.url for l in inbox.links[:2]], ["ryoser://gmail/msg/m1", "ryoser://gmail/msg/m2"])
        plain = gmod.page_for(self.g, "ryoser://gmail/msg/m1")
        self.assertIn("From:  Alice <alice@example.com>", text(plain)); self.assertIn("report.pdf", text(plain))
        self.assertIn("https://example.org/report", [l.url for l in plain.links])
        html = gmod.page_for(self.g, "ryoser://gmail/msg/m2")
        self.assertIn("now", text(html))
        self.assertEqual([l.url for l in html.links], ["https://shop.example/x"])      # tracker param stripped, image never fetched
        drive = gmod.page_for(self.g, "ryoser://drive")
        self.assertEqual([l.url for l in drive.links], ["ryoser://drive/folder/f1", "ryoser://drive/file/d1", "ryoser://drive/file/p1"])
        self.assertIn("Goals for Q4", text(gmod.page_for(self.g, "ryoser://drive/file/d1")))
        self.assertEqual(gmod.page_for(self.g, "ryoser://drive/file/p1").links[0].url, "ryoser://drive/get/p1")
        cal = text(gmod.page_for(self.g, "ryoser://calendar"))
        self.assertIn("Standup", cal); self.assertIn("Room 4", cal); self.assertIn("all day", cal)

    def test_requests_ask_only_for_fields_they_show(self):
        self.sign_in(); gmod.page_for(self.g, "ryoser://gmail")
        calls = [q for q in G.state["queries"] if "/gmail/" in q]
        self.assertTrue(calls and all("fields=" in q for q in calls), calls)
        before = web.STATS.wire; gmod.page_for(self.g, "ryoser://calendar")
        self.assertGreater(web.STATS.wire, before)                    # API traffic is on the data meter too

    def test_expired_access_token_refreshes_once_and_retries(self):
        self.sign_in()
        G.state["expire_at1"] = True
        self.assertIn("Standup", text(gmod.page_for(self.g, "ryoser://calendar")))
        self.assertEqual((G.state["rejected"], G.state["refreshes"]), (1, 1))

    def test_not_signed_in_shows_hub_and_logout_revokes(self):
        self.assertIn("Configured, not signed in", text(gmod.page_for(self.g, "ryoser://gmail")))
        self.sign_in(); self.g.logout()
        self.assertEqual(G.state["revoked"], ["RT1"]); self.assertFalse(self.g.logged_in())


class GoogleShellTests(Base):
    def test_full_flow_in_the_shell(self):
        from harness import Session
        G.state.clear()
        cfg = tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False)
        c = self.cfg
        cfg.write("ryoser.google = { " + ", ".join(f'{k} = "{v}"' for k, v in c.items()) + " }\n"
                  f'ryoser.ai = {{ provider = "anthropic", api_key = "k", base_url = "{self.base}", model = "m", confirm = false }}\n')
        cfg.close()
        browser = f"{sys.executable} {Path(__file__).parent}/fake_browser.py %s"
        s = Session(env={"RYOSER_CONFIG": cfg.name, "BROWSER": browser})
        try:
            def run(cmd, wait=2.0):
                s.send(b"\x1bx"); s.send(cmd.encode(), 0.4); s.send(b"\r", wait)
            run("google-login", 3.0)                                   # opens the "browser", loopback completes the OAuth
            scr = "\n".join(s.screen())
            self.assertIn("Signed in as me@example.com", scr)
            run("gmail", 2.5)
            scr = "\n".join(s.screen())
            self.assertIn("GMAIL", scr); self.assertIn("slám ém", scr); self.assertIn("Weekly report", scr)
            s.send(b"]"); s.send(b"\r", 2.0)                           # open the first message
            self.assertIn("From:  Alice", "\n".join(s.screen()))
            s.send(b"\x1bI", 2.5)                                      # M-I: AI summary of the email (no confirm in this config)
            self.assertIn("AI-SAW from=True link=True", " ".join("\n".join(s.screen()).split()))
            s.send(b"\x1bp", 0.6); s.send(b"b", 1.0)                   # back to the message tab, then back to the inbox from memory
            self.assertIn("GMAIL", "\n".join(s.screen()))
            run("drive", 2.5); s.send(b"]"); s.send(b"]"); s.send(b"]"); s.send(b"\r", 2.5)   # …third entry: the PDF
            self.assertIn("Download to the downloads folder", "\n".join(s.screen()))
            s.send(b"]", 0.4); s.send(b"\r", 2.5)                      # select + press the download link
            files = list((Path(s.tmp.name) / "dl").glob("*.pdf"))
            self.assertEqual([f.name for f in files], ["scan.pdf"])
            self.assertEqual(files[0].read_bytes(), PDF)
            self.assertEqual(G.state["pdf_auth"], "Bearer AT1")        # downloaded with the OAuth token
            run("calendar", 2.5)
            self.assertIn("Standup", "\n".join(s.screen()))
            run("google-logout", 2.0)
            self.assertEqual(G.state.get("revoked"), ["RT1"])
        finally:
            s.close(); os.unlink(cfg.name)


if __name__ == "__main__":
    unittest.main()
