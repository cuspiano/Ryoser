"""ryoser.google — read-only Gmail, Drive and Calendar through Google's official OAuth 2.0 + REST APIs.

This is NOT a login to the google.com web pages: those need JavaScript and refuse text browsers.
Instead you authorise Ryoser (your own OAuth client, "Desktop app" type) and Ryoser reads the data
through the APIs, asking only for the fields it displays, over a pooled gzip connection.

Flow: authorization-code + PKCE with a loopback redirect (http://127.0.0.1:<port>/). If your browser is
on another machine, copy the address of the page that fails to load and paste it into Ryoser.
Tokens live in ~/.local/share/ryoser/google.json (mode 0600) and never appear on screen or in logs.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, quote, urlencode, urlparse

from . import web
from .web import A, B, Block, C, D, Document, H, Link, N, Run, _row, fmt_bytes

SCOPE_URLS = {
    "gmail": "https://www.googleapis.com/auth/gmail.readonly",
    "drive": "https://www.googleapis.com/auth/drive.readonly",
    "calendar": "https://www.googleapis.com/auth/calendar.readonly",
}
DEFAULT_ENDPOINTS = {
    "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
    "token_url": "https://oauth2.googleapis.com/token",
    "revoke_url": "https://oauth2.googleapis.com/revoke",
    "gmail_base": "https://gmail.googleapis.com/gmail/v1",
    "drive_base": "https://www.googleapis.com/drive/v3",
    "calendar_base": "https://www.googleapis.com/calendar/v3",
}
EXPORT_TYPES = {"application/vnd.google-apps.document": "text/plain",
                "application/vnd.google-apps.spreadsheet": "text/csv",
                "application/vnd.google-apps.presentation": "text/plain"}


class GoogleError(Exception):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64url(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ───────────────────────────── OAuth ─────────────────────────────

class Login:
    """One sign-in attempt: a loopback listener plus the authorisation URL to open in any browser."""

    def __init__(self, g: "Google"):
        self.g = g
        self.state = secrets.token_urlsafe(16)
        self.verifier = secrets.token_urlsafe(48)
        self.event = threading.Event()
        self.code: Optional[str] = None
        self.error: Optional[str] = None
        login = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                q = parse_qs(urlparse(self.path).query)
                if "code" in q or "error" in q:
                    login._accept(q)
                ok = login.code is not None
                body = ("<html><body style='font-family:sans-serif'><h3>Ryoser</h3><p>"
                        + ("Signed in. You can close this tab and return to the terminal." if ok
                           else "Sign-in was not completed: " + (login.error or "unknown error")) + "</p></body></html>").encode()
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.timeout = 0.4
        self.port = self.server.server_address[1]
        self.redirect = f"http://127.0.0.1:{self.port}/"
        challenge = _b64url(hashlib.sha256(self.verifier.encode()).digest())
        params = {"client_id": g.client_id, "redirect_uri": self.redirect, "response_type": "code",
                  "scope": " ".join(g.scopes()), "state": self.state, "code_challenge": challenge,
                  "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent"}
        self.url = g.ep["auth_url"] + ("&" if "?" in g.ep["auth_url"] else "?") + urlencode(params)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        try:
            while not self.event.is_set():
                self.server.handle_request()
        finally:
            self.server.server_close()

    def _accept(self, q: dict) -> None:
        if q.get("state", [""])[0] != self.state:
            self.error = "state mismatch (possible forged redirect) — start the sign-in again"
        elif "error" in q:
            self.error = q["error"][0]
        else:
            self.code = q["code"][0]
        self.event.set()

    def submit_manual(self, text: str) -> None:
        """Paste either the full redirect URL or just the code."""
        text = text.strip()
        if text.startswith(("http://", "https://")):
            self._accept(parse_qs(urlparse(text).query))
        elif text:
            self.code = text
            self.event.set()

    def wait(self, timeout: float = 300.0) -> str:
        if not self.event.wait(timeout):
            raise GoogleError("Sign-in timed out (5 minutes)")
        if self.code is None:
            raise GoogleError(self.error or "Sign-in was cancelled")
        return self.code

    def cancel(self) -> None:
        self.error = self.error or "cancelled"
        self.event.set()


class Google:
    def __init__(self, cfg: dict, token_path: Path):
        self.cfg = cfg or {}
        self.token_path = Path(token_path)
        self.ep = {k: str(self.cfg.get(k) or v).rstrip("/") if k.endswith("_base") else str(self.cfg.get(k) or v)
                   for k, v in DEFAULT_ENDPOINTS.items()}
        self.client_id = str(self.cfg.get("client_id") or "")
        self.client_secret = str(self.cfg.get("client_secret") or "")
        self.lock = threading.Lock()

    # ── configuration / state ──
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def scopes(self) -> list:
        wanted = self.cfg.get("scopes") or ["gmail", "drive", "calendar"]
        if isinstance(wanted, dict):
            wanted = list(wanted.values())
        out = ["openid", "email"]
        for w in wanted:
            out.append(SCOPE_URLS.get(str(w), str(w)) if str(w) in SCOPE_URLS or str(w).startswith("https://") else "")
        return [s for s in dict.fromkeys(out) if s]

    def _load(self) -> dict:
        try:
            return json.loads(self.token_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, tok: dict) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.token_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(tok, fh)
        os.chmod(self.token_path, 0o600)

    def logged_in(self) -> bool:
        return bool(self._load().get("refresh_token"))

    def email(self) -> str:
        return self._load().get("email", "")

    def begin_login(self) -> Login:
        if not self.configured():
            raise GoogleError("Set ryoser.google.client_id and client_secret in config.lua (M-x init-config shows how).")
        return Login(self)

    def _token_request(self, data: dict) -> dict:
        body = urlencode(data).encode()
        req = urllib.request.Request(self.ep["token_url"], data=body, method="POST", headers={
            "Content-Type": "application/x-www-form-urlencoded", "User-Agent": web.USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read(1 << 20)
        except urllib.error.HTTPError as exc:
            try:
                err = json.loads(exc.read(65536).decode("utf-8", "replace"))
                msg = err.get("error_description") or err.get("error") or ""
            except ValueError:
                msg = ""
            raise GoogleError(f"Google refused the request (HTTP {exc.code}){': ' + msg if msg else ''}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise GoogleError(f"Could not reach Google: {getattr(exc, 'reason', exc)}") from None
        web.STATS.add(wire=len(body) + len(raw))
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise GoogleError("Google sent an unreadable answer") from None

    def finish_login(self, login: Login) -> str:
        code = login.wait()
        tok = self._token_request({"client_id": self.client_id, "client_secret": self.client_secret, "code": code,
                                   "code_verifier": login.verifier, "grant_type": "authorization_code",
                                   "redirect_uri": login.redirect})
        if not tok.get("refresh_token"):
            raise GoogleError("Google returned no refresh token — remove Ryoser at myaccount.google.com/permissions and sign in again")
        email = ""
        try:                                           # the id_token is only used to show who is signed in
            payload = tok.get("id_token", "").split(".")[1]
            email = json.loads(_unb64url(payload)).get("email", "")
        except (IndexError, ValueError):
            pass
        self._save({"refresh_token": tok["refresh_token"], "access_token": tok.get("access_token", ""),
                    "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60, "email": email})
        return email

    def access_token(self, force_refresh: bool = False) -> str:
        with self.lock:
            tok = self._load()
            if not tok.get("refresh_token"):
                raise GoogleError("Not signed in to Google — run google-login (M-x)")
            if force_refresh or not tok.get("access_token") or time.time() >= tok.get("expires_at", 0):
                fresh = self._token_request({"client_id": self.client_id, "client_secret": self.client_secret,
                                             "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
                tok["access_token"] = fresh.get("access_token", "")
                tok["expires_at"] = time.time() + int(fresh.get("expires_in", 3600)) - 60
                self._save(tok)
            return tok["access_token"]

    def logout(self) -> None:
        tok = self._load()
        if tok.get("refresh_token"):
            try:
                self._token_request_revoke(tok["refresh_token"])
            except GoogleError:
                pass
        try:
            self.token_path.unlink()
        except OSError:
            pass

    def _token_request_revoke(self, token: str) -> None:
        req = urllib.request.Request(self.ep["revoke_url"], data=urlencode({"token": token}).encode(), method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            urllib.request.urlopen(req, timeout=15).read(1024)
        except (urllib.error.URLError, OSError) as exc:
            raise GoogleError(str(exc)) from None

    # ── API ──
    def get(self, url: str, params: Optional[dict] = None, raw: bool = False):
        """GET a Google API URL. JSON by default; raw=True returns bytes (exports, file contents)."""
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params, doseq=True, quote_via=quote)
        for attempt in (0, 1):
            headers = {"Authorization": "Bearer " + self.access_token(force_refresh=attempt == 1),
                       "Accept-Encoding": "gzip", "Accept": "*/*" if raw else "application/json",
                       "User-Agent": web.USER_AGENT}
            try:
                resp = web.http_request("GET", url, headers, None, use_cookies=False)
            except (OSError, RuntimeError) as exc:
                raise GoogleError(f"Could not reach Google: {exc}") from None
            try:
                body, wire, _trunc = web.read_body(resp, (resp.headers.get("Content-Encoding") or "").lower(), 8 << 20)
                resp.close(reusable=True)
            except Exception:
                resp.close(reusable=False)
                raise
            web.STATS.add(wire=wire + len(str(resp.headers)) + resp.req_bytes, raw=len(body))
            if resp.status == 401 and attempt == 0:
                continue
            if resp.status >= 400:
                try:
                    msg = json.loads(body.decode("utf-8", "replace"))["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    msg = ""
                hint = {403: "access denied — is this API enabled for your project and scope granted?",
                        404: "not found", 429: "rate limited — try again shortly"}.get(resp.status, "request failed")
                raise GoogleError(f"Google API HTTP {resp.status}: {hint}" + (f"\n{msg}" if msg else ""))
            if raw:
                return body
            try:
                return json.loads(body.decode("utf-8"))
            except ValueError:
                raise GoogleError("Google sent an unreadable answer") from None
        raise GoogleError("Google rejected the credentials — sign in again")


# ───────────────────────────── pages ─────────────────────────────

def _hdr(value: str) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def _when(value: str) -> str:
    try:
        return parsedate_to_datetime(value).astimezone().strftime("%d %b %H:%M")
    except (TypeError, ValueError):
        return (value or "")[:16]


def _doc(title: str, url: str, blocks: list, links: list, kind: str) -> Document:
    return Document(title, url, blocks, links, "API", "text/plain", kind=kind)


def text_blocks(text: str, links: list) -> list:
    """Plain text → paragraphs, with URLs turned into numbered links."""
    blocks = []
    for para in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        runs, pos = [], 0
        flat = " ".join(para.split()) if not re.search(r"^[>|]|^\s{2,}", para, re.M) else para
        for m in re.finditer(r"https?://[^\s<>\"')\]]+", flat):
            runs.append(Run(flat[pos:m.start()], N, None))
            url = m.group().rstrip(".,;:!?")
            if len(links) < 2000:
                links.append(Link(url, url))
                idx = len(links) - 1
                shown = url if len(url) <= 60 else url[:57] + "…"
                runs += [Run(shown, A, idx), Run(f"[{idx + 1}]", D, idx)]
            pos = m.start() + len(url)
        runs.append(Run(flat[pos:], N, None))
        if "\n" in flat:
            blocks.append(Block("pre", True, 0, "", runs, 0))
        elif any(r.text.strip() for r in runs):
            blocks.append(Block("p", True, 0, "", runs, 0))
    return blocks


def _link_row(label: str, idx: int, prefix: str = "", suffix: str = "", spaced: bool = False) -> Block:
    runs = [Run(prefix, D, None)] if prefix else []
    runs += [Run(label, A, idx), Run(f" [{idx + 1}]", D, idx)]
    if suffix:
        runs.append(Run(suffix, D, None))
    return Block("pre", spaced, 0, "", runs, 0)


def hub_page(g: Google) -> Document:
    rows = [_row(H, "§ GOOGLE"), _row(D, "Read-only access through Google's official APIs (OAuth), not the google.com login page.")]
    links: list = []
    if not g.configured():
        rows += [_row(N, "Not configured.", spaced=True),
                 _row(N, "1. console.cloud.google.com → create a project → enable the Gmail, Drive and Calendar APIs"),
                 _row(N, "2. APIs & Services → Credentials → Create OAuth client ID → type “Desktop app”"),
                 _row(N, "3. In config.lua:  ryoser.google.client_id = ...   ryoser.google.client_secret = ..."),
                 _row(D, "   (M-x init-config writes a template with these lines)"),
                 _row(D, "Tip: while the OAuth consent screen is in “Testing”, Google expires the login after 7 days;"),
                 _row(D, "publish it (unverified is fine for personal use) to stay signed in.")]
    elif not g.logged_in():
        rows += [_row(N, "Configured, not signed in.", spaced=True), _row(N, "Run  google-login  (M-x).")]
    else:
        rows.append(_row(N, f"Signed in as {g.email() or '(account)'}", spaced=True))
        for label, url in (("Gmail — inbox", "ryoser://gmail"), ("Drive — my files", "ryoser://drive"),
                           ("Calendar — upcoming", "ryoser://calendar")):
            links.append(Link(label, url))
            rows.append(_link_row(label, len(links) - 1, "  ", spaced=len(links) == 1))
        rows.append(_row(D, "Palette: gmail-search · drive-search · google-logout", spaced=True))
    return _doc("Google", "ryoser://google", rows, links, "google")


def _need_login(g: Google) -> Optional[Document]:
    if g.configured() and g.logged_in():
        return None
    return hub_page(g)


def gmail_list(g: Google, q: str = "in:inbox", page_token: str = "", n: int = 15) -> Document:
    base = g.ep["gmail_base"]
    params = {"q": q, "maxResults": n, "fields": "messages/id,nextPageToken"}
    if page_token:
        params["pageToken"] = page_token
    data = g.get(f"{base}/users/me/messages", params)
    rows = [_row(H, "§ GMAIL" + (f"   {q}" if q != "in:inbox" else "")),
            _row(D, "Enter open · b back · M-x gmail-search · M-i ask the AI about a message")]
    links: list = []
    for m in data.get("messages", []):
        meta = g.get(f"{base}/users/me/messages/{m['id']}", {
            "format": "metadata", "metadataHeaders": ["From", "Subject", "Date"],
            "fields": "id,snippet,labelIds,payload/headers"})
        hd = {h["name"].lower(): h["value"] for h in meta.get("payload", {}).get("headers", [])}
        sender = parseaddr(_hdr(hd.get("from", "")))
        who = sender[0] or sender[1] or "?"
        unread = "UNREAD" in meta.get("labelIds", [])
        subject = _hdr(hd.get("subject", "")) or "(no subject)"
        links.append(Link(subject, f"ryoser://gmail/msg/{m['id']}"))
        rows.append(_link_row(subject, len(links) - 1, ("● " if unread else "  "),
                              f"   {_when(hd.get('date', ''))}", spaced=len(links) == 1))
        rows.append(_row(D if not unread else N, f"    {who[:40]} — {(meta.get('snippet') or '')[:90]}"))
    if not links:
        rows.append(_row(D, "No messages.", spaced=True))
    if data.get("nextPageToken"):
        links.append(Link("older messages", "ryoser://gmail?" + urlencode({"q": q, "page": data["nextPageToken"]})))
        rows.append(_link_row("older messages →", len(links) - 1, "", "", True))
    return _doc("Gmail", "ryoser://gmail" + ("" if q == "in:inbox" and not page_token else "?" + urlencode(
        {k: v for k, v in (("q", q), ("page", page_token)) if v})), rows, links, "gmail")


def _walk(part: dict, out: dict) -> None:
    mime = part.get("mimeType", "")
    if part.get("filename"):
        out["attachments"].append((part["filename"], part.get("body", {}).get("size", 0)))
    elif mime in ("text/plain", "text/html") and part.get("body", {}).get("data"):
        charset = "utf-8"
        for h in part.get("headers", []):
            m = re.search(r"charset=\"?([\w-]+)", h.get("value", "")) if h.get("name", "").lower() == "content-type" else None
            if m:
                charset = m.group(1)
        out.setdefault(mime, []).append((_unb64url(part["body"]["data"]), charset))
    for sub in part.get("parts", []) or []:
        _walk(sub, out)


def gmail_message(g: Google, msg_id: str) -> Document:
    msg = g.get(f"{g.ep['gmail_base']}/users/me/messages/{msg_id}", {
        "format": "full", "fields": "id,labelIds,payload(mimeType,filename,headers,body(data,size),parts)"})
    payload = msg.get("payload", {})
    hd = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    subject = _hdr(hd.get("subject", "")) or "(no subject)"
    rows = [_row(H, f"§ {subject}"[:200]),
            _row(N, f"From:  {_hdr(hd.get('from', ''))}"), _row(N, f"To:    {_hdr(hd.get('to', ''))[:200]}"),
            _row(D, f"Date:  {_when(hd.get('date', ''))}")]
    if hd.get("cc"):
        rows.append(_row(D, f"Cc:    {_hdr(hd['cc'])[:200]}"))
    parts: dict = {"attachments": []}
    top = dict(payload)
    _walk(top, parts)
    links: list = []
    body_blocks: list = []
    if parts.get("text/plain"):
        raw, cs = parts["text/plain"][0]
        body_blocks = text_blocks(raw.decode(cs, "replace"), links)
    elif parts.get("text/html"):
        raw, cs = parts["text/html"][0]
        sub = web._document_from_bytes("ryoser://gmail/msg/" + msg_id, raw, "text/html", cs, "", False)
        body_blocks, links = sub.blocks, sub.links
    else:
        body_blocks = [Block("p", True, 0, "", [Run("(this message has no text body)", D, None)], 0)]
    rows.append(_row(D, "─" * 40, spaced=True))
    rows += body_blocks
    if parts["attachments"]:
        rows.append(_row(H, "§ ATTACHMENTS (not downloaded)", spaced=True))
        for name, size in parts["attachments"]:
            rows.append(_row(D, f"  {name}  {fmt_bytes(int(size))}"))
    return _doc(subject, f"ryoser://gmail/msg/{msg_id}", rows, links, "gmailmsg")


def drive_list(g: Google, folder: str = "root", q: str = "") -> Document:
    query = f"name contains '{q.replace(chr(39), chr(92) + chr(39))}' and trashed=false" if q else f"'{folder}' in parents and trashed=false"
    data = g.get(f"{g.ep['drive_base']}/files", {
        "q": query, "pageSize": 40, "orderBy": "folder,name",
        "fields": "files(id,name,mimeType,size,modifiedTime),nextPageToken"})
    rows = [_row(H, "§ DRIVE" + (f"   search: {q}" if q else "")),
            _row(D, "Enter open (Docs/Sheets/text show here, other files download) · b back · M-x drive-search")]
    links: list = []
    for f in data.get("files", []):
        is_dir = f["mimeType"] == "application/vnd.google-apps.folder"
        url = f"ryoser://drive/folder/{f['id']}" if is_dir else f"ryoser://drive/file/{f['id']}"
        links.append(Link(f["name"], url))
        when = (f.get("modifiedTime") or "")[:10]
        size = "" if is_dir or not f.get("size") else fmt_bytes(int(f["size"]))
        rows.append(_link_row(f["name"] + ("/" if is_dir else ""), len(links) - 1, "▸ " if is_dir else "  ",
                              f"   {size} {when}".rstrip(), spaced=len(links) == 1))
    if not links:
        rows.append(_row(D, "Nothing here.", spaced=True))
    url = "ryoser://drive" if folder == "root" and not q else (f"ryoser://drive?{urlencode({'q': q})}" if q else f"ryoser://drive/folder/{folder}")
    return _doc("Drive", url, rows, links, "drive")


def drive_file(g: Google, file_id: str) -> Document:
    base = g.ep["drive_base"]
    meta = g.get(f"{base}/files/{file_id}", {"fields": "id,name,mimeType,size,modifiedTime"})
    mime, name = meta["mimeType"], meta["name"]
    url = f"ryoser://drive/file/{file_id}"
    header = [_row(H, f"§ {name}"), _row(D, f"{mime} · modified {(meta.get('modifiedTime') or '')[:10]}")]
    links: list = []
    if mime in EXPORT_TYPES:
        text = g.get(f"{base}/files/{file_id}/export", {"mimeType": EXPORT_TYPES[mime]}, raw=True).decode("utf-8", "replace")
        blocks = text_blocks(text, links) if mime != "application/vnd.google-apps.spreadsheet" else [
            Block("pre", False, 0, "", [Run(text, C, None)], 0)]
        return _doc(name, url, header + [_row(D, "", spaced=False)] + blocks, links, "drivefile")
    if (mime.startswith("text/") or mime in ("application/json", "application/xml")) and int(meta.get("size") or 0) <= (1 << 20):
        text = g.get(f"{base}/files/{file_id}", {"alt": "media"}, raw=True).decode("utf-8", "replace")
        return _doc(name, url, header + [Block("pre", True, 0, "", [Run(text, C, None)], 0)], links, "drivefile")
    links.append(Link("Download", f"ryoser://drive/get/{file_id}"))
    rows = header + [_row(N, f"Not a text file ({fmt_bytes(int(meta.get('size') or 0))}).", spaced=True),
                     _link_row("Download to the downloads folder", 0, "  ")]
    return _doc(name, url, rows, links, "drivefile")


def calendar_list(g: Google, n: int = 25) -> Document:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = g.get(f"{g.ep['calendar_base']}/calendars/primary/events", {
        "timeMin": now, "maxResults": n, "singleEvents": "true", "orderBy": "startTime",
        "fields": "items(id,summary,start,end,location,description)"})
    rows = [_row(H, "§ CALENDAR — upcoming"), _row(D, "Read-only · primary calendar")]
    last_day = None
    for ev in data.get("items", []):
        start = ev.get("start", {})
        stamp = start.get("dateTime") or start.get("date") or ""
        try:
            dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            day = dt.astimezone().strftime("%a %d %b %Y").upper() if "T" in stamp else dt.strftime("%a %d %b %Y").upper()
            clock = dt.astimezone().strftime("%H:%M") if "T" in stamp else "all day"
        except ValueError:
            day, clock = stamp[:10], ""
        if day != last_day:
            rows.append(_row(H, day, spaced=True))
            last_day = day
        rows.append(_row(N, f"  {clock:<8} {ev.get('summary') or '(no title)'}"))
        if ev.get("location"):
            rows.append(_row(D, f"           @ {ev['location'][:80]}"))
        if ev.get("description"):
            rows.append(_row(D, "           " + " ".join(ev["description"].split())[:100]))
    if len(rows) == 2:
        rows.append(_row(D, "No upcoming events.", spaced=True))
    return _doc("Calendar", "ryoser://calendar", rows, [], "calendar")


def page_for(g: Google, url: str) -> Document:
    """Build the page for a ryoser://google|gmail|drive|calendar URL."""
    u = urlparse(url)
    head, path = u.netloc, [p for p in u.path.split("/") if p]
    q = parse_qs(u.query)
    if head == "google":
        return hub_page(g)
    gate = _need_login(g)
    if gate is not None:
        return gate
    if head == "gmail":
        if len(path) == 2 and path[0] == "msg":
            return gmail_message(g, path[1])
        return gmail_list(g, q.get("q", ["in:inbox"])[0], q.get("page", [""])[0])
    if head == "drive":
        if len(path) == 2 and path[0] == "file":
            return drive_file(g, path[1])
        if len(path) == 2 and path[0] == "folder":
            return drive_list(g, path[1])
        return drive_list(g, "root", q.get("q", [""])[0])
    if head == "calendar":
        return calendar_list(g)
    raise GoogleError(f"Unknown Google page: {url}")
