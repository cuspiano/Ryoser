"""ryoser.shell — the Ryoser frame: tab bar, omnibox, status line, prompts, commands and the event loop.

Reader tabs are drawn by the shell itself; Carbonyl / Browsh tabs run on a pty in the page region
(see ryoser.engine). History, bookmarks and downloads belong to the shell, not to any engine.
"""
from __future__ import annotations

import itertools
import os
import queue
import select
import shutil
import signal
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import urlencode, urlparse

from . import pages, web, rss as rmod
from .downloads import DownloadManager
from .engine import EngineProc, engine_command
from . import ai
from . import config as cfgmod
from . import google as gmod
from .luacfg import LuaError
from .store import Store
from .term import ESC, Key, KeyParser, RawTerminal, Screen, apply_theme, sid, terminal_size, write
from .web import Document, display_width, fmt_bytes

ENGINES = ("reader", "carbonyl", "browsh")
BADGE = {"reader": "R", "carbonyl": "C", "browsh": "B"}
STYLE_KEY = {web.N: "text", web.B: "bold", web.H: "accent", web.A: "link", web.C: "code", web.D: "dim", web.F: "field",
             web.CSS_TEXT: "site_text", web.CSS_HEADING: "site_heading", web.CSS_LINK: "site_link",
             web.CSS_MUTED: "site_muted", web.CSS_CODE: "site_code", web.CSS_PANEL: "site_panel", web.CSS_BORDER: "site_border"}
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
MIN_ROWS, MIN_COLS = 8, 40


@dataclass
class Command:
    name: str
    desc: str
    keys: str
    fn: Callable
    reader: tuple = ()          # plain keys that run it in reader tabs


@dataclass(eq=False)
class Tab:
    id: int
    doc: Document
    kind: str = "reader"                      # reader | carbonyl | browsh
    url: str = ""
    title: str = ""
    info: str = ""
    history: list = field(default_factory=list)
    hpos: int = -1
    loading: bool = False
    request_id: int = 0
    # reader view state
    scroll: int = 0
    selected: Optional[int] = None
    docs: OrderedDict = field(default_factory=OrderedDict)
    scrolls: dict = field(default_factory=dict)
    find_term: str = ""
    find_hits: list = field(default_factory=list)
    find_i: int = 0
    lkey: tuple = ()
    lines: list = field(default_factory=list)
    texts: list = field(default_factory=list)
    link_line: dict = field(default_factory=dict)
    order: list = field(default_factory=list)
    view: dict = field(default_factory=dict)  # per-page options, e.g. history filter
    # engine state
    proc: Optional[EngineProc] = None


class Prompt:
    def __init__(self, label: str, text: str = "", complete: Optional[Callable] = None,
                 accept: Optional[Callable] = None, kind: str = "line", engine: Optional[str] = None,
                 hint: str = "", mask: bool = False):
        self.mask = mask
        self.label, self.text, self.cur = label, text, len(text)
        self.complete, self.accept, self.kind, self.engine, self.hint = complete, accept, kind, engine, hint
        self.items: list = []
        self.sel = -1
        self.refresh()

    def refresh(self) -> None:
        self.items = self.complete(self.text)[:8] if self.complete else []
        self.sel = -1

    def insert(self, s: str) -> None:
        self.text = self.text[:self.cur] + s + self.text[self.cur:]
        self.cur += len(s)
        self.refresh()

    def value(self):
        if 0 <= self.sel < len(self.items):
            return self.items[self.sel][2]
        return self.text


class Shell:
    def __init__(self, store: Store, start_url: Optional[str] = None, engine: Optional[str] = None,
                 cfg: Optional[cfgmod.Config] = None):
        self.store = store
        self.cfg = cfg or cfgmod.Config()
        self.rows, self.cols = terminal_size()
        self.scr = Screen()
        self.scr.resize(self.rows, self.cols)
        self.wake_r, self.wake_w = os.pipe()
        for fd in (self.wake_r, self.wake_w):
            os.set_blocking(fd, False)
        self.dm = DownloadManager(store, notify=self._wake_dl)
        self.jobs: queue.Queue = queue.Queue()
        self.kp = KeyParser()
        self.tabs: list[Tab] = []
        self.active = 0
        self.next_id = 1
        self.prompt: Optional[Prompt] = None
        self.leader = False
        self.msg, self.msg_until = "", 0.0
        self.dirty, self.running = True, True
        self.resize_flag = False
        self.feed_refreshing = False
        self._active_theme_doc = None
        self._ai_animation_frame = 0
        self.dl_dirty, self.dl_last = False, 0.0
        self.mouse_modes: tuple = ()
        self.cursor_shown = False
        self.overlay_prev: set = set()
        self.last_title = ""
        self.cli_engine = engine
        self.heavy_ok = False
        self.budget_warned = False
        self.queue_busy = False
        self.hint_mode: Optional[dict] = None
        self.ai_ok = False
        self._g = None
        self._g_cfg: dict = {}
        self.google_login = None
        self.ai_id = 0
        self.closed: list = []
        self.commands, self.chords, self.reader_map = [], {}, {}
        self.apply_config(startup=True)
        if start_url or not self._restore_session():
            self.new_tab()
        if start_url:
            self.go(start_url, engine or self.default_engine, self.tab)

    # ───────────────────────── geometry ─────────────────────────
    @property
    def tab(self) -> Tab:
        return self.tabs[self.active]

    @property
    def page_top(self) -> int:                 # 1-based screen row of the page region's first row
        return 3

    @property
    def page_rows(self) -> int:
        return max(3, self.rows - 3)

    @property
    def vertical_tabs(self) -> bool:
        return getattr(self, "tab_layout", "horizontal") == "vertical" and not self._engine_live(self.tab)

    @property
    def sidebar_width(self) -> int:
        requested = int(self.cfg.get("tab_sidebar_width"))
        return max(14, min(requested, max(14, self.cols // 3)))

    @property
    def page_left(self) -> int:
        return self.cfg.get("margin") + (self.sidebar_width + 1 if self.vertical_tabs else 0)

    @property
    def vw(self) -> int:
        available = self.cols - self.page_left - self.cfg.get("margin") - 1
        return max(20, min(available, self.cfg.get("content_width")))

    def say(self, text: str, secs: float = 4.0) -> None:
        self.msg, self.msg_until = text, time.time() + secs
        self.dirty = True

    def _wake(self) -> None:
        try:
            os.write(self.wake_w, b"x")
        except (BlockingIOError, OSError):
            pass

    def _wake_dl(self) -> None:
        self.dl_dirty = True
        self._wake()

    # ───────────────────────── commands ─────────────────────────
    def _build_commands(self) -> list:
        C = Command
        return [
            C("new-tab", "Open a new tab", "M-t", self.cmd_new_tab),
            C("close-tab", "Close this tab (quits on the last one)", "M-w", self.close_tab),
            C("next-tab", "Next tab", "M-n", lambda: self.cycle_tab(1)),
            C("prev-tab", "Previous tab", "M-p", lambda: self.cycle_tab(-1)),
            C("switch-tab", "Pick a tab by name", "M-j", self.cmd_switch_tab),
            C("open", "Go to an address or search (history suggestions)", "M-l", self.cmd_omnibox),
            C("palette", "Command palette", "M-x", self.cmd_palette),
            C("history", "History page", "M-h", lambda: self.open_internal("history")),
            C("downloads", "Downloads page", "M-d", lambda: self.open_internal("downloads")),
            C("bookmarks", "Bookmarks page", "M-b", lambda: self.open_internal("bookmarks")),
            C("bookmark", "Bookmark / unbookmark this page", "M-m", self.cmd_bookmark),
            C("save-offline", "Keep this page on this device for offline reading (0 extra bytes)", "M-s", self.cmd_save_offline),
            C("read-later", "Queue this page / selected link to fetch later, when you have a connection", "M-a", self.cmd_read_later),
            C("saved", "Saved pages and the read-later queue", "M-v", lambda: self.open_internal("saved")),
            C("feed", "Open your RSS / Atom feed inbox", "M-f", lambda: self.open_internal("feed")),
            C("feed-add", "Subscribe to an RSS / Atom feed", "", self.cmd_add_feed),
            C("refresh-feeds", "Refresh every subscribed RSS / Atom feed", "", self.cmd_refresh_feeds),
            C("manage-feeds", "Manage subscribed feed sources", "", lambda: self.open_internal("feeds")),
            C("toggle-tab-layout", "Switch between horizontal and vertical tabs", "", self.cmd_toggle_tab_layout),
            C("toggle-reader-css", "Toggle CSS-aware colours, typography and page boxes", "", self.cmd_toggle_reader_css),
            C("toggle-adblock", "Toggle built-in ad and tracker filtering", "", self.cmd_toggle_adblock),
            C("fetch-queue", "Fetch every queued page now and keep it offline", "", self.cmd_fetch_queue),
            C("offline", "Offline mode on/off: read only what is on this device", "M-o", self.cmd_toggle_offline),
            C("load-more", "Load the rest of a page that was cut short", "", self.cmd_load_more),
            C("set-page-budget", "Max data per page, in KB (default 256)", "", self.cmd_set_budget),
            C("set-session-budget", "Warn when this session passes N MB (0 = off)", "", self.cmd_set_session_budget),
            C("toggle-heavy-warning", "Warn before starting Carbonyl / Browsh", "", self.cmd_toggle_heavy_warning),
            C("switch-engine", "Re-open this page in the next engine", "M-e", self.cmd_switch_engine),
            C("reload", "Reload", "M-r", self.cmd_reload),
            C("back", "Back", "M-Left", self.cmd_back),
            C("forward", "Forward", "M-Right", self.cmd_forward),
            C("download", "Download a URL into the downloads folder", "", self.cmd_download),
            C("open-with", "Open a URL in a chosen engine", "", self.cmd_open_with),
            C("copy-url", "Copy this page's URL", "", self.cmd_copy_url),
            C("toggle-focus", "Reader focus mode: main content only", "", self.cmd_toggle_focus),
            C("find", "Find in page (reader tabs)", "", self.cmd_find),
            C("list-links", "List the links on this page (reader tabs)", "", self.cmd_list_links),
            C("set-engine", "Choose the engine for new tabs", "", self.cmd_set_engine),
            C("set-downloads-dir", "Choose the downloads folder", "", self.cmd_set_downloads_dir),
            C("clear-history", "Delete all history", "", self.cmd_clear_history),
            C("help", "Keyboard guide", "", lambda: self.open_internal("help")),
            C("reload-config", "Re-read config.lua (theme, keys, options)", "", self.cmd_reload_config),
            C("show-config", "Show the loaded config, errors and key bindings", "", lambda: self.open_internal("config")),
            C("init-config", "Create a documented config.lua if you don't have one", "", self.cmd_init_config),
            C("google", "Google hub: Gmail, Drive, Calendar (read-only, via OAuth)", "", lambda: self.open_url(self.tab, "ryoser://google", "reader")),
            C("google-login", "Sign in to Google (OAuth in your normal browser)", "", self.cmd_google_login),
            C("google-logout", "Sign out of Google and revoke Ryoser's access", "", self.cmd_google_logout),
            C("gmail", "Gmail inbox", "", lambda: self.open_url(self.tab, "ryoser://gmail", "reader")),
            C("gmail-search", "Search Gmail (e.g. from:alice is:unread)", "", self.cmd_gmail_search),
            C("drive", "Google Drive", "", lambda: self.open_url(self.tab, "ryoser://drive", "reader")),
            C("drive-search", "Search Google Drive by file name", "", self.cmd_drive_search),
            C("calendar", "Upcoming Google Calendar events", "", lambda: self.open_url(self.tab, "ryoser://calendar", "reader")),
            C("ask-ai", "Ask the AI a question about this page", "M-i", self.cmd_ask),
            C("summarize", "AI summary of this page", "M-I", self.cmd_summarize),
            C("translate", "AI translation of this page (language: ryoser.ai.language)", "", self.cmd_translate),
            C("hints", "Link hints: type letters to open a link or press a button", "", self.cmd_hints),
            C("hints-tab", "Link hints, opening in a new tab", "", lambda: self.cmd_hints(True)),
            C("undo-close-tab", "Re-open the tab you just closed", "M-u", self.cmd_undo_close_tab),
            C("save-text", "Save this page as a .txt file in the downloads folder", "", self.cmd_save_text),
            C("view-source", "Show the page's HTML source (from the cache)", "", self.cmd_view_source),
            C("clear-cookies", "Delete all cookies (signs you out of sites)", "", self.cmd_clear_cookies),
            C("quit", "Quit Ryoser", "M-q", self.cmd_quit),
        ]

    READER_DEFAULTS = {
        "new-tab": ("t",), "close-tab": ("q", "w"), "next-tab": ("Tab",), "prev-tab": ("BTab",),
        "open": ("g", "C-l", "o"), "palette": (":",), "bookmark": ("m",), "reload": ("r",),
        "back": ("H", "b", "Backspace"), "forward": ("L",), "download": ("S",), "copy-url": ("y",),
        "find": ("/",), "list-links": ("l",), "toggle-focus": ("e",), "load-more": ("+",),
        "read-later": ("Q",), "help": ("?",), "hints": ("f",), "hints-tab": ("F",),
        "undo-close-tab": ("U",), "save-text": (), "view-source": (),
        "ask-ai": ("i",), "summarize": ("I",),
    }

    def _reader_commands(self) -> list:
        C = Command
        pg = self._page
        return [
            C("scroll-down", "Scroll down a line", "", lambda: self.scroll_by(1), ("j", "Down", "C-n")),
            C("scroll-up", "Scroll up a line", "", lambda: self.scroll_by(-1), ("k", "Up", "C-p")),
            C("page-down", "Scroll down a page", "", lambda: self.scroll_by(pg()), (" ", "PgDn")),
            C("page-up", "Scroll up a page", "", lambda: self.scroll_by(-pg()), ("PgUp",)),
            C("half-page-down", "Scroll down half a page", "", lambda: self.scroll_by(pg() // 2), ("d",)),
            C("half-page-up", "Scroll up half a page", "", lambda: self.scroll_by(-(pg() // 2)), ("u",)),
            C("scroll-top", "Go to the top", "", lambda: setattr(self.tab, "scroll", 0), ("Home", "0")),
            C("scroll-bottom", "Go to the bottom", "", lambda: self.scroll_by(len(self.tab.lines)), ("End", "$")),
            C("link-next", "Select the next link", "", lambda: self.select_link(1), ("]",)),
            C("link-prev", "Select the previous link", "", lambda: self.select_link(-1), ("[",)),
            C("link-open", "Open the selected link", "", self.open_selected, ("Enter",)),
            C("link-open-tab", "Open the selected link in a new tab", "", lambda: self.open_selected(new_tab=True), ("T",)),
            C("find-next", "Next find match", "", lambda: self.find_step(1), ("n",)),
            C("find-prev", "Previous find match", "", lambda: self.find_step(-1), ("N",)),
        ]

    def _lua_callable(self, fn) -> Callable:
        return lambda: fn()

    def _lua_host(self, action: str, *args):
        tab = self.tab
        if action == "open":
            self.go(str(args[0]), (args[1] if len(args) > 1 and args[1] in ENGINES else "reader"), tab)
        elif action == "notify":
            self.say(str(args[0]) if args else "", 6)
        elif action == "run":
            cmd = next((c for c in self.commands if c.name == args[0]), None)
            if cmd is None:
                raise LuaError(f"ryoser.run: no command named {args[0]!r}")
            cmd.fn()
        elif action == "prompt":
            label, default, fn = (list(args) + ["", "", None])[:3]
            self.open_prompt(Prompt(str(label), str(default or ""), None, lambda v, _e=None: fn(v) if fn else None))
        elif action == "current_url":
            return tab.url
        elif action == "current_title":
            return tab.title
        return None

    def apply_config(self, startup: bool = False) -> None:
        cfg, store = self.cfg, self.store
        cfg.host = self._lua_host
        errors = list(cfg.errors)
        # appearance
        apply_theme(cfg.theme_defs(), cfg.truecolor or bool(cfg.get("truecolor")))
        self.scr.invalidate()
        # settings that config.lua overrides
        store.overrides = {k: cfg.opt[k] for k in cfgmod.STORE_KEYS if k in cfg.opt}
        web.CONFIG.update(budget=int(store.setting("budget_kb") or 256) * 1024, user_agent=cfg.get("user_agent"),
                          accept_language=cfg.get("accept_language"), search_default=cfg.search_default,
                          search_engines=dict(cfg.search_engines), page_cache=bool(cfg.get("page_cache")),
                          cookies=cfg.get("cookies"), reader_css=bool(cfg.get("reader_css")),
                          adblock=bool(cfg.get("adblock")), adblock_domains=list(cfg.adblock_domains),
                          adblock_keywords=list(cfg.adblock_keywords))
        self.tab_layout = cfg.opt.get("tab_layout") or self.store.setting("tab_layout") or "horizontal"
        entries = cfg.rss_feed_entries or [{"url": url, "title": "", "space": "General"} for url in cfg.rss_feeds]
        for entry in entries:
            try:
                web.safe_url(entry["url"])
                self.store.add_feed(entry["url"], entry.get("title", ""), entry.get("space", "General"))
            except ValueError as exc:
                errors.append(f"ryoser.rss.feeds: {exc}")
        if startup and cfg.get("cookies") == "persistent":
            web.cookies_load()
        self.focus = bool(store.setting("focus"))
        self.default_engine = self.cli_engine if self.cli_engine in ENGINES else (store.setting("engine") or "reader")
        # commands and keys
        base = self._build_commands()
        for c in base:
            c.reader = self.READER_DEFAULTS.get(c.name, ())
        base += self._reader_commands()
        for name, desc, fn in cfg.commands:
            base.append(Command(name, desc or "(your command)", "", self._lua_callable(fn)))
        self.commands = base
        self.chords = {c.keys: c for c in base if c.keys}
        for n in range(1, 10):
            self.chords[f"M-{n}"] = Command(f"goto-tab-{n}", "", "", lambda n=n: self.goto_tab(n - 1))
        self.reader_map = {k: c for c in base for k in c.reader}
        for n in range(1, 10):
            self.reader_map[str(n)] = Command(f"goto-link-{n}", "", "", lambda n=n: self._digit_link(n))
        for key, reader in cfg.unbinds:
            (self.reader_map if reader else self.chords).pop(key, None)
        by_name = {c.name: c for c in base}
        for key, target, reader in cfg.binds:
            cmd = by_name.get(target) if isinstance(target, str) else Command("lua-key", "", "", self._lua_callable(target))
            if cmd is None:
                errors.append(f"bind {key}: no command named {target!r}")
                continue
            (self.reader_map if reader else self.chords)[key] = cmd
        cfg.errors = errors
        if errors:
            self.say(f"config.lua: {errors[0]}" + (f"  (+{len(errors) - 1} more — M-x show-config)" if len(errors) > 1 else ""), 12)
        elif not startup:
            self.say("Config reloaded", 4)
        self.dirty = True

    def cmd_reload_config(self) -> None:
        self.cfg = cfgmod.Config.load(self.cfg.path)
        self.apply_config()
        for t in self.tabs:
            t.lkey = ()
            if t.doc.kind == "config":
                self.refresh_internal(t)

    def cmd_init_config(self) -> None:
        try:
            path = cfgmod.write_template(self.cfg.path)
            self.say(f"Wrote a documented template to {path} — edit it, then run reload-config", 10)
        except FileExistsError:
            self.say(f"{self.cfg.path} already exists", 6)

    def _lazy_tab(self, url: str) -> Tab:
        host = urlparse(url).netloc or url
        note = web.Block("pre", False, 0, "", [web.Run("Restored tab — loads when you open it.", web.D, None)], 0)
        doc = Document(host, url, [note], [], "LAZY", "text/plain", kind="lazy")
        tab = Tab(self.next_id, doc, url=url, title=host)
        self.next_id += 1
        self.tabs.append(tab)
        return tab

    def _restore_session(self) -> bool:
        if self.cfg.get("restore_session") != "lazy":
            return False
        sess = self.store.setting("session")
        items = [t for t in (sess.get("tabs") if isinstance(sess, dict) else []) or []
                 if isinstance(t, dict) and str(t.get("url", "")).startswith(("http://", "https://"))]
        if not items:
            return False
        for item in items[:12]:
            self._lazy_tab(item["url"])
        self.active = max(0, min(int(sess.get("active", 0)), len(self.tabs) - 1))
        return True

    def _save_session(self) -> None:
        if self.cfg.get("restore_session") != "lazy":
            self.store.set_setting("session", None)
            return
        keep = [(i, t) for i, t in enumerate(self.tabs) if t.url.startswith(("http://", "https://"))]
        active = next((n for n, (i, _t) in enumerate(keep) if i == self.active), 0)
        self.store.set_setting("session", {"tabs": [{"url": t.url} for _i, t in keep], "active": active})

    def engine_available(self, name: str) -> bool:
        return name == "reader" or engine_command(name, "http://x/") is not None

    # ───────────────────────── tabs ─────────────────────────
    def home_doc(self) -> Document:
        avail = {e: self.engine_available(e) for e in ENGINES}
        return pages.home_page(self.store, avail, self.store.downloads_dir)

    def new_tab(self, activate: bool = True) -> Tab:
        doc = self.home_doc()
        tab = Tab(self.next_id, doc, url=doc.url, title="Ryoser")
        self.next_id += 1
        self.tabs.append(tab)
        if activate:
            self.active = len(self.tabs) - 1
            self._apply_active()
        return tab

    def _engine_live(self, tab: Tab) -> bool:
        return tab.proc is not None and tab.proc.exit_code is None

    def _apply_active(self) -> None:
        tab = self.tab
        self.scr.invalidate()
        self._active_theme_doc = None
        if self._engine_live(tab):
            self.scr.owned = set(range(2, self.rows - 1))
            write(tab.proc.tr.activate_seq())
            tab.proc.request_redraw(self.page_top)
        else:
            write(f"{ESC}[?6l{ESC}[r{ESC}[?25l")
            self.scr.owned = set()
        self.sync_mouse()
        self.dirty = True
        if tab.doc.kind == "lazy":
            tab.doc.kind = "loading"
            self.open_url(tab, tab.url, "reader")

    def goto_tab(self, i: int) -> None:
        if 0 <= i < len(self.tabs) and i != self.active:
            self.active = i
            self._apply_active()

    def cycle_tab(self, d: int) -> None:
        if len(self.tabs) > 1:
            self.goto_tab((self.active + d) % len(self.tabs))

    def close_tab(self, tab: Optional[Tab] = None) -> None:
        tab = tab or self.tab
        if tab.url.startswith(("http://", "https://")):
            self.closed.append({"url": tab.url, "kind": tab.kind})
            del self.closed[:-20]
        if tab.proc:
            tab.proc.close()
            tab.proc = None
        idx = self.tabs.index(tab)
        if len(self.tabs) == 1:
            self.running = False
            return
        self.tabs.pop(idx)
        if idx < self.active or self.active >= len(self.tabs):
            self.active = max(0, self.active - 1)
        self._apply_active()

    # ───────────────────────── navigation ─────────────────────────
    def go(self, text: str, engine: Optional[str], tab: Tab) -> None:
        if text.strip().startswith("ryoser://"):
            self.open_url(tab, text.strip(), "reader")
            return
        try:
            url, is_search = web.normalize_input(text)
        except ValueError as exc:
            self.say(str(exc))
            return
        engine = engine or tab.kind
        if is_search and engine != "reader" and url.startswith(web.SEARCH_URL):
            url = "https://duckduckgo.com/?q=" + url[len(web.SEARCH_URL):]
        self.open_url(tab, url, engine)

    def open_url(self, tab: Tab, url: str, engine: Optional[str] = None, force: bool = False,
                 add_history: bool = True) -> None:
        engine = engine or tab.kind
        if url.startswith("ryoser://"):
            self._navigate_ryoser(tab, url, add_history)
            return
        if engine == "reader":
            if tab.proc:
                tab.proc.close()
                tab.proc = None
                tab.kind = "reader"
                if tab is self.tab:
                    self._apply_active()
            tab.kind = "reader"
            self._navigate_reader(tab, url, add_history, force)
        else:
            self._open_engine(tab, engine, url, add_history)

    def _navigate_reader(self, tab: Tab, url: str, add_history: bool, force: bool, budget: Optional[int] = None,
                         post: Optional[tuple] = None) -> None:
        self._remember_scroll(tab)
        tab.request_id += 1
        token = tab.request_id
        tab.loading = True
        self.say("Loading…", 30)

        def worker() -> None:
            try:
                doc = web.fetch_document(url, force, on_binary=self.dm.adopt, budget=budget,
                                         method="POST" if post else "GET", data=post[0] if post else None,
                                         content_type=post[1] if post else "")
                self.jobs.put((tab, token, doc, None, add_history))
            except Exception as exc:
                self.jobs.put((tab, token, None, str(exc), add_history))
            self._wake()

        threading.Thread(target=worker, daemon=True).start()

    def _remember_scroll(self, tab: Tab) -> None:
        if tab.url.startswith(("http://", "https://")):
            tab.scrolls[tab.url] = tab.scroll

    def poll_jobs(self) -> None:
        while True:
            try:
                item = self.jobs.get_nowait()
            except queue.Empty:
                return
            if item[0] == "ai":
                self._finish_ai(*item[1:])
                continue
            if item[0] == "ai-delta":
                self._accept_ai_delta(*item[1:])
                continue
            if item[0] == "glogin":
                self._finish_google_login(*item[1:])
                continue
            if item[0] == "feeds":
                self._finish_feed_refresh(item[1])
                continue
            tab, token, doc, error, add_history = item
            if tab not in self.tabs or tab.request_id != token:
                continue
            tab.loading = False
            self.dirty = True
            if error:
                tab.doc = web.make_error(tab.url, error)
                tab.doc.kind = "error"
                tab.scroll, tab.selected = 0, None
                tab.title = "Unable to load"
                self.say("Page failed to load")
                continue
            if doc.kind == "download":
                self.say(f"Downloading {doc.title} → {self.store.downloads_dir}  (M-d for progress)", 6)
                self.dl_dirty = True
                continue
            tab.doc, tab.url, tab.title = doc, doc.url, doc.title
            tab.info = f"{doc.source.upper()} ↓{fmt_bytes(doc.wire)} {doc.ms}ms"
            if add_history:
                del tab.history[tab.hpos + 1:]
                if not tab.history or tab.history[-1] != doc.url:
                    tab.history.append(doc.url)
                tab.hpos = len(tab.history) - 1
            tab.docs[doc.url] = doc
            tab.docs.move_to_end(doc.url)
            while len(tab.docs) > 8:
                tab.docs.popitem(last=False)
            tab.scroll, tab.selected = 0, None
            if not doc.url.startswith("ryoser://"):
                self.store.add_visit(doc.url, doc.title, "reader")
            if time.time() - web._jar_state["saved"] > 5:
                web.cookies_save()
            if doc.source == "stale":
                self.say(f"⚠ {doc.status} · showing the last saved copy", 8)
            elif doc.source == "offline":
                self.say("OFFLINE · showing the copy saved on this device")
            elif doc.truncated:
                self.say(f"Cut short at {fmt_bytes(doc.wire)} (budget or dropped connection) — press + to load the rest", 8)
            else:
                self.say(f"{doc.source.upper()} · ↓{fmt_bytes(doc.wire)} · {doc.ms}ms · {len(doc.links)} links")
            self.check_session_budget()

    def check_session_budget(self) -> None:
        limit = int(self.store.setting("session_mb") or 0) * 1024 * 1024
        if limit and web.STATS.wire > limit and not self.budget_warned:
            self.budget_warned = True
            self.say(f"⚠ This session has used {fmt_bytes(web.STATS.wire)} — over your {fmt_bytes(limit)} budget", 10)

    def _open_engine(self, tab: Tab, engine: str, url: str, add_history: bool = True) -> None:
        argv = engine_command(engine, url, (self.store.setting("engine_args") or {}).get(engine))
        if argv is None:
            self.say(f"{engine} not found on PATH — run install-carbonyl.sh or see the README", 6)
            return
        if web.CONFIG["offline"]:
            self.say("Offline mode: engines can't read saved pages — use the reader (M-o to go online)", 6)
            return
        if self.store.setting("warn_heavy") and not self.heavy_ok:
            def accept(_yes, tab=tab, engine=engine, url=url, add_history=add_history):
                self.heavy_ok = True
                self._open_engine(tab, engine, url, add_history)
            self.open_prompt(Prompt(f"{engine} loads scripts, images and styles — far more data than the reader. Continue? (y/n)",
                                    "", None, accept, kind="confirm"))
            return
        if tab.proc:
            tab.proc.close()
        env = dict(os.environ)
        env["XDG_DOWNLOAD_DIR"] = str(self.store.downloads_dir)       # best effort for engines that honour it
        tab.proc = EngineProc(engine, argv, self.page_top, self.page_rows, self.cols, env)
        tab.kind, tab.url, tab.title = engine, url, urlparse(url).netloc or url
        tab.doc = Document(tab.title, url, [], [], engine.upper(), "terminal")
        tab.loading, tab.info = False, engine.upper()
        tab.request_id += 1
        if add_history:
            del tab.history[tab.hpos + 1:]
            tab.history.append(url)
            tab.hpos = len(tab.history) - 1
        self.store.add_visit(url, "", engine)
        if tab is self.tab:
            self._apply_active()
        self.say(f"{engine} → {url}")

    def cmd_back(self) -> None:
        tab = self.tab
        if tab.hpos > 0:
            self._go_history(tab, tab.hpos - 1)
        else:
            self.say("No previous page")

    def cmd_forward(self) -> None:
        tab = self.tab
        if tab.hpos < len(tab.history) - 1:
            self._go_history(tab, tab.hpos + 1)
        else:
            self.say("No next page")

    def _go_history(self, tab: Tab, pos: int) -> None:
        self._remember_scroll(tab)
        tab.hpos = pos
        url = tab.history[pos]
        memo = tab.docs.get(url) if tab.kind == "reader" else None
        if memo:
            tab.request_id += 1
            tab.loading = False
            tab.doc, tab.url, tab.title, tab.selected = memo, url, memo.title, None
            tab.scroll = tab.scrolls.get(url, 0)
            self.say("Restored from memory · 0 bytes")
        else:
            self.open_url(tab, url, tab.kind, add_history=False)

    def cmd_reload(self) -> None:
        tab = self.tab
        if tab.kind != "reader":
            self.open_url(tab, tab.url, tab.kind, add_history=False)
        elif tab.url.startswith(("http://", "https://")):
            self.open_url(tab, tab.url, "reader", force=True, add_history=False)
        elif tab.url.startswith("ryoser://") and tab.doc.kind in self.GOOGLE_KINDS:
            self._navigate_ryoser(tab, tab.url, False)
        else:
            self.refresh_internal(tab)

    def cmd_switch_engine(self) -> None:
        tab = self.tab
        if not tab.url.startswith(("http://", "https://")):
            self.say("Open a web page first")
            return
        order = ENGINES[ENGINES.index(tab.kind) + 1:] + ENGINES[:ENGINES.index(tab.kind)]
        for name in order:
            if self.engine_available(name):
                self.open_url(tab, tab.url, name)
                return
        self.say("No other engine is installed")

    # ───────────────────────── internal pages ─────────────────────────
    def _build_internal(self, kind: str, tab: Optional[Tab] = None) -> Document:
        if kind == "history":
            return pages.history_page(self.store, (tab.view.get("q", "") if tab else ""))
        if kind == "bookmarks":
            return pages.bookmarks_page(self.store)
        if kind == "downloads":
            return pages.downloads_page(self.store, self.dm)
        if kind == "saved":
            return pages.saved_page(self.store, web.CONFIG["offline"])
        if kind == "feed":
            return pages.feed_page(self.store, bool(tab.view.get("feed_unread", False)) if tab else False)
        if kind == "feeds":
            return pages.feeds_page(self.store)
        if kind == "config":
            return pages.config_page(self.cfg, self.commands, self.chords, self.reader_map)
        if kind == "help":
            return pages.help_page(self.commands)
        return self.home_doc()

    def open_internal(self, kind: str) -> None:
        tab = next((t for t in self.tabs if t.doc.kind == kind and t.proc is None), None)
        if tab is None:
            tab = self.tab if (self.tab.doc.kind == "home" and not self.tab.history) else self.new_tab(activate=False)
        if tab.proc:
            tab.proc.close()
            tab.proc = None
        tab.kind = "reader"
        tab.doc = self._build_internal(kind, tab)
        tab.url, tab.title, tab.selected, tab.scroll = tab.doc.url, tab.doc.title, None, 0
        tab.loading = False
        tab.request_id += 1
        self.goto_tab(self.tabs.index(tab))
        self._apply_active()

    def refresh_internal(self, tab: Tab) -> None:
        kind = tab.doc.kind
        if kind not in ("history", "bookmarks", "downloads", "saved", "feed", "feeds", "config", "home", "help"):
            return
        keep = tab.doc.meta[tab.selected] if tab.selected is not None and tab.selected < len(tab.doc.meta) else None
        tab.doc = self._build_internal(kind, tab)
        tab.selected = tab.doc.meta.index(keep) if keep in tab.doc.meta else None
        self.dirty = True

    def refresh_downloads(self) -> None:
        if self.dl_dirty and time.time() - self.dl_last > 0.25:
            self.dl_dirty, self.dl_last = False, time.time()
            for t in self.tabs:
                if t.doc.kind in ("downloads", "saved", "feed", "feeds"):
                    self.refresh_internal(t)
            self.dirty = True

    # ───────────────────────── prompts ─────────────────────────
    def _suggest(self, text: str) -> list:
        rows = self.store.suggest(text) if text.strip() else self.store.recent(8)
        return [(e["title"] or e["url"], e["url"], e["url"]) for e in rows]

    def open_prompt(self, prompt: Prompt) -> None:
        self.prompt = prompt
        if self._engine_live(self.tab):
            write(f"{ESC}[?6l")
        self.sync_mouse()
        self.dirty = True

    def close_prompt(self) -> None:
        self.prompt = None
        tab = self.tab
        if self._engine_live(tab):
            write(tab.proc.tr.activate_seq())
            tab.proc.request_redraw(self.page_top)
        else:
            write(f"{ESC}[?25l")
        self.cursor_shown = False
        self.sync_mouse()
        self.scr.invalidate()
        self.dirty = True

    def prompt_key(self, key: Key) -> None:
        p, n = self.prompt, key.name
        if p.kind == "confirm":
            accept = p.accept
            self.close_prompt()
            if n in ("y", "Y"):
                accept(True)
            return
        if n in ("Esc", "C-g", "C-c"):
            self.close_prompt()
        elif n == "Enter":
            accept, value, engine = p.accept, p.value(), p.engine
            self.close_prompt()
            if accept:
                accept(value, engine)
        elif n in ("Down", "C-n", "Tab") and p.items:
            p.sel = (p.sel + 1) % len(p.items)
        elif n in ("Up", "C-p", "BTab") and p.items:
            p.sel = (p.sel - 1) % len(p.items)
        elif n == "M-e" and p.engine is not None:
            p.engine = ENGINES[(ENGINES.index(p.engine) + 1) % len(ENGINES)]
        elif n == "Backspace":
            if p.cur:
                p.text, p.cur = p.text[:p.cur - 1] + p.text[p.cur:], p.cur - 1
                p.refresh()
        elif n == "Del":
            p.text = p.text[:p.cur] + p.text[p.cur + 1:]
            p.refresh()
        elif n in ("Left", "C-b"):
            p.cur = max(0, p.cur - 1)
        elif n in ("Right", "C-f"):
            p.cur = min(len(p.text), p.cur + 1)
        elif n in ("Home", "C-a"):
            p.cur = 0
        elif n in ("End", "C-e"):
            p.cur = len(p.text)
        elif n == "C-u":
            p.text, p.cur = p.text[p.cur:], 0
            p.refresh()
        elif n == "C-k":
            p.text = p.text[:p.cur]
            p.refresh()
        elif n == "C-w":
            head = p.text[:p.cur].rstrip()
            cut = head.rfind(" ") + 1
            p.text, p.cur = p.text[:cut] + p.text[p.cur:], cut
            p.refresh()
        elif n == "Paste":
            p.insert(key.text.replace("\r", "").replace("\n", " "))
        elif len(n) == 1 and n.isprintable():
            p.insert(n)

    def cmd_omnibox(self) -> None:
        tab = self.tab
        text = tab.url if tab.url.startswith(("http://", "https://")) else ""
        engine = tab.kind if tab.kind in ENGINES and tab.proc or tab.doc.kind == "page" else self.default_engine
        self.open_prompt(Prompt("GO", text, self._suggest, lambda v, e, t=tab: self.go(v, e, t), engine=engine,
                                hint="Enter go · ↑↓ suggestions · M-e engine · Esc cancel"))

    def cmd_new_tab(self) -> None:
        self.new_tab()
        tab = self.tab
        self.open_prompt(Prompt("GO", "", self._suggest, lambda v, e, t=tab: self.go(v, e, t),
                                engine=self.default_engine, hint="Enter go · ↑↓ suggestions · M-e engine · Esc cancel"))

    def cmd_palette(self) -> None:
        def complete(text: str) -> list:
            terms = text.lower().split()
            hits = [c for c in self.commands if all(t in (c.name + " " + c.desc).lower() for t in terms)]
            hits.sort(key=lambda c: (not c.name.startswith(terms[0]) if terms else False, c.name))
            return [(c.name, f"{c.desc}   {c.keys}".strip(), c.name) for c in hits]

        def accept(value, _engine=None):
            cmd = next((c for c in self.commands if c.name == value), None)
            if cmd is None and isinstance(value, str):
                hits = complete(value)
                cmd = next((c for c in self.commands if hits and c.name == hits[0][2]), None)
            if cmd:
                cmd.fn()
        self.open_prompt(Prompt("RUN", "", complete, accept, hint="Enter run · ↑↓ choose · Esc cancel"))

    def cmd_switch_tab(self) -> None:
        def complete(text: str) -> list:
            terms = text.lower().split()
            out = []
            for i, t in enumerate(self.tabs):
                label = f"{i + 1} {BADGE[t.kind]}  {t.title or t.url}"
                if all(x in (label + " " + t.url).lower() for x in terms):
                    out.append((label, t.url, i))
            return out
        self.open_prompt(Prompt("TAB", "", complete, lambda v, _e=None: self.goto_tab(v) if isinstance(v, int) else None,
                                hint="Enter switch · Esc cancel"))

    def cmd_find(self) -> None:
        tab = self.tab
        if tab.proc:
            self.say("Find works in reader tabs")
            return
        self.open_prompt(Prompt("FIND", tab.find_term, None, lambda v, _e=None: v and self.find(v)))

    def cmd_download(self) -> None:
        tab = self.tab
        default = tab.doc.links[tab.selected].url if tab.selected is not None and tab.selected < len(tab.doc.links) and tab.doc.links[tab.selected].url else tab.url
        if not default.startswith(("http://", "https://")):
            default = ""

        def accept(value, _e=None):
            if value.strip():
                url = value.strip()
                if not url.startswith(("http://", "https://")):
                    url = "https://" + url
                self.dm.start_url(url)
                self.say(f"Downloading → {self.store.downloads_dir}  (M-d)")
        self.open_prompt(Prompt("DOWNLOAD", default, None, accept))

    def cmd_open_with(self) -> None:
        def accept(value, engine):
            self.go(value, engine, self.tab)
        self.open_prompt(Prompt("OPEN WITH", "", self._suggest, accept, engine=self.default_engine,
                                hint="M-e cycles the engine · Enter opens in this tab"))

    def cmd_set_engine(self) -> None:
        def complete(_t: str) -> list:
            return [(e, "available" if self.engine_available(e) else "not installed", e) for e in ENGINES]

        def accept(value, _e=None):
            if value in ENGINES:
                self.default_engine = value
                self.store.set_setting("engine", value)
                self.say(f"New tabs now use {value}")
        self.open_prompt(Prompt("ENGINE", "", complete, accept))

    def cmd_set_downloads_dir(self) -> None:
        def accept(value, _e=None):
            if value.strip():
                self.store.set_setting("downloads_dir", os.path.expanduser(value.strip()))
                self.say(f"Downloads → {self.store.downloads_dir}")
        self.open_prompt(Prompt("DOWNLOADS DIR", str(self.store.downloads_dir), None, accept))

    def cmd_clear_history(self) -> None:
        def accept(_yes):
            n = self.store.clear_history()
            for t in self.tabs:
                if t.doc.kind == "history":
                    self.refresh_internal(t)
            self.say(f"Deleted {n} history entries")
        self.open_prompt(Prompt("Delete ALL history? (y/n)", "", None, accept, kind="confirm"))

    def cmd_quit(self) -> None:
        n = self.dm.active_count()
        if n:
            self.open_prompt(Prompt(f"{n} download(s) active — quit anyway? (y/n)", "", None,
                                    lambda _y: setattr(self, "running", False), kind="confirm"))
        else:
            self.running = False

    def cmd_bookmark(self) -> None:
        tab = self.tab
        if not tab.url.startswith(("http://", "https://")):
            self.say("Only web pages can be bookmarked")
            return
        added = self.store.toggle_bookmark(tab.url, tab.title if tab.title != tab.url else "")
        self.say("★ Bookmark saved" if added else "Bookmark removed")
        for t in self.tabs:
            if t.doc.kind in ("bookmarks", "home"):
                self.refresh_internal(t)

    # ───────────────────────── forms ─────────────────────────
    def activate_field(self, tab: Tab, idx: int) -> None:
        doc = tab.doc
        fi, xi = doc.links[idx].field
        form = doc.forms[fi]
        f = form.fields[xi]

        def refresh(i: int = idx) -> None:
            web.update_field_display(doc, i)
            tab.lkey = ()
            self.dirty = True

        if f.kind in ("text", "password", "textarea"):
            def accept(v, _e=None):
                f.value = v
                refresh()
                texts = [g for g in form.fields if g.kind in ("text", "password", "textarea")]
                if self.cfg.get("submit_on_enter") and len(texts) == 1 and f.kind != "textarea":
                    self.submit_form(tab, form, None)
            self.open_prompt(Prompt((f.name or "field").upper(), f.value, None, accept, mask=f.kind == "password",
                                    hint="Enter save" + (" and search" if len([g for g in form.fields if g.kind in ("text", "password")]) == 1 else "") + " · Esc cancel"))
        elif f.kind == "checkbox":
            f.checked = not f.checked
            refresh()
            self.say(f"{f.name or 'checkbox'}: {'on' if f.checked else 'off'}")
        elif f.kind == "radio":
            for j, g in enumerate(form.fields):
                if g.kind == "radio" and g.name == f.name and g.checked and g is not f:
                    g.checked = False
                    other = next((i for i, l in enumerate(doc.links) if l.field == (fi, j)), None)
                    if other is not None:
                        refresh(other)
            f.checked = True
            refresh()
        elif f.kind == "select":
            items = [(lab or val, "", val) for val, lab in f.options]

            def complete(text: str) -> list:
                return [i for i in items if text.lower() in i[0].lower()]

            def accept_sel(v, _e=None):
                if any(v == val for _l, _d, val in items):
                    f.value = v
                    refresh()
            self.open_prompt(Prompt((f.name or "choose").upper(), "", complete, accept_sel, hint="Enter choose · ↑↓ · Esc cancel"))
        elif f.kind == "submit":
            self.submit_form(tab, form, f)

    def submit_form(self, tab: Tab, form, submit) -> None:
        method, url, body, ctype = web.build_form_request(form, tab.doc.url, submit)
        self.say("Sending…" if method == "POST" else "Searching…", 30)
        if method == "GET":
            self.open_url(tab, url, "reader")
        else:
            self._navigate_reader(tab, url, True, True, post=(body, ctype))

    # ───────────────────────── RSS / Atom feeds ─────────────────────────
    def cmd_add_feed(self) -> None:
        tab = self.tab
        discovered = list(tab.doc.feeds) if self.cfg.rss_auto_discover else []
        default = discovered[0]["url"] if discovered else ""
        hint = (f"Autodiscovered {len(discovered)} feed(s) on this page; leave blank to add them all."
                if discovered else "Paste an RSS 2.0, RDF or Atom feed URL.")

        def accept(value, _e=None, discovered=discovered):
            value = value.strip()
            urls = [(f["url"], f.get("title", "")) for f in discovered] if not value else [(value, "")]
            if not urls:
                self.say("No feeds found on this page — paste a feed URL", 6)
                return
            added = 0
            for url, title in urls:
                try:
                    web.safe_url(url)
                    _id, fresh = self.store.add_feed(url, title)
                    added += int(fresh)
                except ValueError as exc:
                    self.say(str(exc), 8)
                    return
            self.say(f"Subscribed to {added} new feed(s)" if added else "Those feed(s) are already subscribed")
            self.cmd_refresh_feeds()

        self.open_prompt(Prompt("RSS / ATOM URL", default, None, accept, hint=hint))

    def cmd_refresh_feeds(self) -> None:
        if web.CONFIG.get("offline"):
            self.say("Offline mode — feed refresh requires a network connection", 6)
            return
        if self.feed_refreshing:
            self.say("Feed refresh is already running")
            return
        feeds = self.store.feeds()
        if not feeds:
            self.say("No feeds subscribed — use M-x feed-add")
            return
        self.feed_refreshing = True
        for t in self.tabs:
            if t.doc.kind in ("feed", "feeds"):
                t.loading = True
        self.say(f"Refreshing {len(feeds)} feed(s)…", 30)

        def worker():
            results = []
            for feed in feeds:
                try:
                    parsed, spent = rmod.fetch_feed(feed["url"])
                    results.append((feed["id"], parsed, "", spent))
                except Exception as exc:
                    results.append((feed["id"], None, str(exc), 0))
            self.jobs.put(("feeds", results))
            self._wake()

        threading.Thread(target=worker, daemon=True).start()

    def _finish_feed_refresh(self, results: list) -> None:
        self.feed_refreshing = False
        success = failed = new_items = total_bytes = 0
        for feed_id, parsed, error, spent in results:
            total_bytes += spent
            if error or parsed is None:
                failed += 1
                self.store.update_feed(feed_id, last_error=(error or "Unknown feed error")[:240])
                continue
            success += 1
            self.store.update_feed(feed_id, title=parsed["title"], site_url=parsed["site_url"],
                                   updated=time.time(), last_error="")
            new_items += self.store.save_feed_items(feed_id, parsed["items"])
        for t in self.tabs:
            if t.doc.kind in ("feed", "feeds"):
                t.loading = False
                self.refresh_internal(t)
        self.say(f"Feeds updated · {success} ok, {failed} failed · {new_items} entries updated · ↓{fmt_bytes(total_bytes)}", 9)
        self.dirty = True

    def cmd_toggle_reader_css(self) -> None:
        enabled = not bool(web.CONFIG.get("reader_css", True))
        web.CONFIG["reader_css"] = enabled
        self.cfg.opt["reader_css"] = enabled
        self._active_theme_doc = None
        for tab in self.tabs:
            if tab.kind == "reader" and tab.url.startswith(("http://", "https://")):
                self.open_url(tab, tab.url, "reader", force=True)
        self.say("CSS-aware Reader " + ("enabled" if enabled else "disabled"))
        self.dirty = True

    def cmd_toggle_adblock(self) -> None:
        enabled = not bool(web.CONFIG.get("adblock", True))
        web.CONFIG["adblock"] = enabled
        self.cfg.opt["adblock"] = enabled
        for tab in self.tabs:
            if tab.kind == "reader" and tab.url.startswith(("http://", "https://")):
                self.open_url(tab, tab.url, "reader", force=True)
        self.say("Ad blocker " + ("enabled" if enabled else "disabled"))
        self.dirty = True

    def cmd_toggle_tab_layout(self) -> None:
        self.tab_layout = "vertical" if self.tab_layout != "vertical" else "horizontal"
        if "tab_layout" not in self.cfg.opt:
            self.store.set_setting("tab_layout", self.tab_layout)
        self._active_theme_doc = None
        for t in self.tabs:
            t.lkey = ()
        self.say(f"Tab layout: {self.tab_layout}")
        self.dirty = True

    # ───────────────────────── Google ─────────────────────────
    GOOGLE_KINDS = ("google", "gmail", "gmailmsg", "drive", "drivefile", "calendar")

    def _google(self) -> "gmod.Google":
        if self._g is None or self._g_cfg != self.cfg.google:
            self._g, self._g_cfg = gmod.Google(self.cfg.google, web.DATA_DIR / "google.json"), dict(self.cfg.google)
        return self._g

    def _navigate_ryoser(self, tab: Tab, url: str, add_history: bool = True) -> None:
        u = urlparse(url)
        head = u.netloc
        if head in ("home", "history", "bookmarks", "downloads", "saved", "feed", "feeds", "config", "help"):
            self.open_internal(head)
            return
        if head == "drive" and u.path.startswith("/get/"):
            self._drive_download(u.path.split("/")[2])
            return
        if head not in ("google", "gmail", "drive", "calendar"):
            self.say(f"Unknown page: {url}")
            return
        if web.CONFIG["offline"]:
            self.say("Offline mode: Google pages need the network (M-o)")
            return
        self._remember_scroll(tab)
        tab.request_id += 1
        token = tab.request_id
        tab.loading = True
        self.say("Asking Google…", 30)
        g = self._google()

        def worker() -> None:
            before, t0 = web.STATS.wire, time.time()
            try:
                doc = gmod.page_for(g, url)
                doc.wire, doc.ms, doc.source = web.STATS.wire - before, int((time.time() - t0) * 1000), "api"
                self.jobs.put((tab, token, doc, None, add_history))
            except Exception as exc:
                self.jobs.put((tab, token, None, str(exc), add_history))
            self._wake()
        threading.Thread(target=worker, daemon=True).start()

    def _drive_download(self, file_id: str) -> None:
        g = self._google()
        self.say("Starting download…")

        def worker() -> None:
            try:
                name = g.get(f"{g.ep['drive_base']}/files/{file_id}", {"fields": "name"}).get("name", "download")
                self.dm.start_url(f"{g.ep['drive_base']}/files/{file_id}?alt=media",
                                  headers={"Authorization": "Bearer " + g.access_token()}, name=name)
                self.say(f"Downloading {name} → {self.store.downloads_dir}  (M-d)", 8)
            except Exception as exc:
                self.say(f"Download failed: {exc}", 8)
            self._wake()
        threading.Thread(target=worker, daemon=True).start()

    def cmd_google_login(self) -> None:
        g = self._google()
        try:
            login = g.begin_login()
        except gmod.GoogleError as exc:
            self.say(str(exc).splitlines()[0], 10)
            self.open_url(self.tab, "ryoser://google", "reader")
            return
        self.google_login = login
        rows = [web._row(web.H, "§ SIGN IN TO GOOGLE"),
                web._row(web.N, "1. Open the link below in any browser and sign in. Ryoser never sees your password.", spaced=True),
                web._row(web.N, "2. Approve read-only access to Gmail, Drive and Calendar."),
                web._row(web.N, "3. This page finishes by itself when the browser reaches http://127.0.0.1:%d/" % login.port),
                web._row(web.D, "   Browser on another machine? Copy the address of the page that fails to load and press  p  to paste it.", spaced=False),
                web._row(web.H, "§ LINK  (y copies it · p pastes the redirect · c cancels)", spaced=True)]
        url = login.url
        for i in range(0, len(url), 76):
            rows.append(web._row(web.C, url[i:i + 76]))
        doc = Document("Google sign-in", "ryoser://googlelogin", rows, [], "LOCAL", "text/plain", kind="googlelogin", meta=[url])
        self.open_doc_in_new_tab(doc)
        self.say("Waiting for Google… (5 minutes)", 30)

        def open_browser() -> None:
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception:
                pass

        def waiter() -> None:
            try:
                email = g.finish_login(login)
                self.jobs.put(("glogin", None, email))
            except Exception as exc:
                self.jobs.put(("glogin", str(exc), ""))
            self._wake()
        threading.Thread(target=open_browser, daemon=True).start()
        threading.Thread(target=waiter, daemon=True).start()

    def _finish_google_login(self, error: Optional[str], email: str) -> None:
        self.google_login = None
        if error:
            self.say(f"Google sign-in failed: {error}", 12)
            return
        self.say(f"Signed in to Google{' as ' + email if email else ''}", 8)
        for t in self.tabs:
            if t.doc.kind == "googlelogin":
                self._navigate_ryoser(t, "ryoser://google", False)
                return

    def cmd_google_logout(self) -> None:
        g = self._google()
        if not g.logged_in():
            self.say("Not signed in to Google")
            return
        self.say("Signing out…")
        threading.Thread(target=lambda: (g.logout(), self.say("Signed out of Google — access revoked"), self._wake()), daemon=True).start()

    def cmd_gmail_search(self) -> None:
        tab = self.tab
        self.open_prompt(Prompt("GMAIL SEARCH", "", None, lambda q, _e=None, t=tab: q.strip() and self.open_url(
            t, "ryoser://gmail?" + urlencode({"q": q.strip()}), "reader"), hint="Gmail syntax works: from:alice is:unread newer_than:7d"))

    def cmd_drive_search(self) -> None:
        tab = self.tab
        self.open_prompt(Prompt("DRIVE SEARCH", "", None, lambda q, _e=None, t=tab: q.strip() and self.open_url(
            t, "ryoser://drive?" + urlencode({"q": q.strip()}), "reader"), hint="File name contains…"))

    # ───────────────────────── AI assistant ─────────────────────────
    SUMMARY_REQUEST = ("Summarize this page for a busy reader: 5-8 short bullets with the key facts, then one line on "
                       "anything that needs action or has a deadline.")

    def cmd_ask(self) -> None:
        self._ai_start("ask")

    def cmd_summarize(self) -> None:
        self._ai_start("summarize")

    def cmd_translate(self) -> None:
        self._ai_start("translate")

    def _ai_start(self, mode: str) -> None:
        try:
            ai.settings(self.cfg.ai)
        except ai.AIError as exc:
            self.say(str(exc).splitlines()[0] + "  (M-x init-config shows an example)", 12)
            return
        tab = self.tab
        if mode == "ask":
            self.open_prompt(Prompt("ASK AI", "", None,
                                    lambda q, _e=None, t=tab: q.strip() and self._ai_send(t, q.strip(), "ask"),
                                    hint="Ask about this page — Enter send · Esc cancel"))
        else:
            self._ai_send(tab, "", mode)

    def _ai_send(self, src: Tab, question: str, mode: str) -> None:
        if not self.ai_ok and self.cfg.ai.get("confirm") is not False:
            host = urlparse(str(self.cfg.ai.get("base_url") or ai.DEFAULTS[str(self.cfg.ai.get("provider") or "anthropic")]["base_url"])).netloc
            def accept(_y, src=src, question=question, mode=mode):
                self.ai_ok = True
                self._ai_send(src, question, mode)
            self.open_prompt(Prompt(f"Send this page's text to {host}? (y/n)", "", None, accept, kind="confirm"))
            return
        s = ai.settings(self.cfg.ai)
        if src.doc.kind == "ai":
            tab, thread = src, src.view["ai"]
        else:
            url = src.url
            tab = next((t for t in self.tabs if t.doc.kind == "ai" and t.view["ai"]["page_url"] == url), None)
            if tab is None:
                thread = {"page_url": url, "page_title": src.title or url, "page_text": "", "messages": [], "log": [],
                          "pending": False, "bytes": 0, "need_fetch": False}
                if src.proc:
                    thread["need_fetch"] = True                  # engine pages are fetched through the reader
                elif src.doc.kind in ("page", "error") + self.GOOGLE_KINDS:
                    thread["page_text"] = ai.page_text(src.doc, self.focus, s["max_chars"])
                tab = self.new_tab()
                tab.view["ai"] = thread
                self.ai_id += 1
                tab.doc = Document("AI", f"ryoser://ai/{self.ai_id}", [], [], "AI", "text/plain", kind="ai")
                tab.url, tab.title = tab.doc.url, "AI · " + thread["page_title"][:30]
            else:
                thread = tab.view["ai"]
                self.goto_tab(self.tabs.index(tab))
        if thread["pending"]:
            self.say("Still waiting for the previous answer")
            return
        lang = s["language"]
        if mode == "summarize":
            request, shown = self.SUMMARY_REQUEST, "Summarize this page"
        elif mode == "translate":
            target = ai.LANGUAGES.get(lang.lower(), lang) if lang else "English"
            request = (f"Translate the main content of this page into {target}. Keep headings and lists. "
                       "Do not add commentary.")
            shown = f"Translate this page into {target}"
        else:
            request, shown = question, question
        thread["log"].append(("q", shown))
        thread["log"].append(("a", ""))
        thread["stream_text"] = ""
        thread["stream_buffer"] = ""
        thread["streaming"] = False
        thread["stream_last_draw"] = 0.0
        thread["pending"], thread["pending_request"] = True, request
        tab.loading = True
        self._refresh_ai(tab)
        max_tokens = max(s["max_tokens"], 4096) if mode == "translate" else None
        focus, cfg_ai = self.focus, dict(self.cfg.ai)

        def worker() -> None:
            try:
                if thread["need_fetch"]:
                    d = web.fetch_document(thread["page_url"])
                    thread["page_text"], thread["need_fetch"] = ai.page_text(d, focus, s["max_chars"]), False
                content = request if thread["messages"] else ai.first_message(
                    thread["page_url"], thread["page_title"], thread["page_text"], request)
                msgs = thread["messages"] + [{"role": "user", "content": content}]
                def emit_delta(delta: str) -> None:
                    # Only the main UI thread mutates conversation/render state.
                    self.jobs.put(("ai-delta", tab, thread, delta))
                    self._wake()
                text, sent, recv = ai.ask_stream(cfg_ai, msgs, ai.system_prompt(lang), max_tokens, emit_delta)
                thread["messages"] = msgs + [{"role": "assistant", "content": text}]
                self.jobs.put(("ai", tab, thread, text, None, sent, recv))
            except (ai.AIError, RuntimeError) as exc:
                self.jobs.put(("ai", tab, thread, "", str(exc), 0, 0))
            except Exception as exc:                              # never let a worker die silently
                self.jobs.put(("ai", tab, thread, "", f"{type(exc).__name__}: {exc}", 0, 0))
            self._wake()
        threading.Thread(target=worker, daemon=True).start()

    def _accept_ai_delta(self, tab: Tab, thread: dict, delta: str) -> None:
        """Apply streamed tokens on the UI thread, batching redraws to avoid flicker."""
        if tab not in self.tabs or not delta:
            return
        thread["stream_buffer"] = thread.get("stream_buffer", "") + delta
        now = time.monotonic()
        if len(thread["stream_buffer"]) < 24 and now - thread.get("stream_last_draw", 0.0) < 0.045:
            return
        thread["stream_text"] = thread.get("stream_text", "") + thread["stream_buffer"]
        thread["stream_buffer"] = ""
        thread["stream_last_draw"] = now
        thread["streaming"] = True
        if thread.get("log") and thread["log"][-1][0] == "a":
            thread["log"][-1] = ("a", thread["stream_text"])
        self._refresh_ai(tab)

    def _finish_ai(self, tab: Tab, thread: dict, text: str, error: Optional[str], sent: int, recv: int) -> None:
        thread["pending"] = False
        partial = thread.get("stream_text", "") + thread.get("stream_buffer", "")
        thread["stream_buffer"] = ""
        thread["streaming"] = False
        thread["revealing"] = False
        if error:
            if partial and thread.get("log") and thread["log"][-1][0] == "a":
                thread["log"][-1] = ("a", partial)
            elif thread.get("log") and thread["log"][-1] == ("a", ""):
                thread["log"].pop()
            thread["log"].append(("e", error))
            tab.loading = False
            self.say("AI request failed", 6)
        else:
            answer = text or partial or "(empty answer)"
            if thread.get("log") and thread["log"][-1][0] == "a":
                thread["log"][-1] = ("a", answer)
            else:
                thread["log"].append(("a", answer))
            thread["stream_text"] = answer
            thread["bytes"] += sent + recv
            tab.loading = False
            self.say(f"ARC AI · streamed · sent {fmt_bytes(sent)}, received {fmt_bytes(recv)}", 8)
        if tab in self.tabs:
            self._refresh_ai(tab)
        self.dirty = True

    def _refresh_ai(self, tab: Tab) -> None:
        thread = tab.view["ai"]
        try:
            s = ai.settings(self.cfg.ai)
            info = f"{s['provider']} · {s['model']} · page text up to {s['max_chars']} chars"
        except ai.AIError:
            info = "AI not configured"
        new = pages.ai_page(thread, info)
        new.url = tab.doc.url
        tab.doc, tab.lkey = new, ()
        tab.scroll = 10 ** 6                                  # follow the conversation to the bottom
        self.dirty = True

    # ───────────────────────── link hints ─────────────────────────
    def _hint_labels(self, n: int) -> list:
        chars = "".join(dict.fromkeys(self.cfg.get("hint_chars").lower()))
        if n <= len(chars):
            return list(chars[:n])
        return ["".join(p) for p in itertools.islice(itertools.product(chars, repeat=2), n)]

    def cmd_hints(self, new_tab: bool = False) -> None:
        tab = self.tab
        if tab.proc:
            return
        self.ensure_layout(tab)
        top, bottom = tab.scroll, tab.scroll + self.page_rows
        visible = [i for i in tab.order if top <= tab.link_line[i] < bottom]
        if not visible:
            self.say("No links on screen")
            return
        labels = self._hint_labels(len(visible))
        self.hint_mode = {"labels": dict(zip(labels, visible)), "rev": dict(zip(visible, labels)), "typed": "",
                          "new_tab": new_tab}
        self.say("HINTS — type the letters · capitals open in a new tab · Esc cancels", 600)

    def hint_key(self, key: Key) -> None:
        hm, n = self.hint_mode, key.name
        if n in ("Esc", "C-g", "C-c"):
            self.hint_mode, self.msg = None, ""
        elif n == "Backspace":
            hm["typed"] = hm["typed"][:-1]
        elif len(n) == 1 and n.lower() in "".join(hm["labels"]):
            typed = hm["typed"] + n.lower()
            if not any(l.startswith(typed) for l in hm["labels"]):
                return
            hm["typed"] = typed
            if typed in hm["labels"]:
                idx, new = hm["labels"][typed], hm["new_tab"] or n.isupper()
                self.hint_mode, self.msg = None, ""
                self.open_link(idx, new)

    # ───────────────────────── more browser features ─────────────────────────
    def cmd_undo_close_tab(self) -> None:
        if not self.closed:
            self.say("No closed tab to restore")
            return
        item = self.closed.pop()
        tab = self.new_tab()
        self.open_url(tab, item["url"], "reader")

    def cmd_save_text(self) -> None:
        tab = self.tab
        if tab.proc or tab.doc.kind not in ("page", "error"):
            self.say("Saving as text works for pages opened in the reader")
            return
        lines, _ = web.layout(tab.doc.blocks, 80, self.focus and tab.doc.kind == "page")
        text = f"{tab.title}\n{tab.url}\n\n" + "\n".join("".join(seg[0] for seg in l) for l in lines) + "\n"
        import re as _re
        slug = _re.sub(r"[^\w.-]+", "-", tab.title or "page", flags=_re.UNICODE).strip("-.")[:60] or "page"
        directory = self.store.downloads_dir
        try:
            directory.mkdir(parents=True, exist_ok=True)
            from .downloads import unique_path
            path = unique_path(directory, slug + ".txt")
            path.write_text(text, encoding="utf-8")
            self.say(f"Saved text → {path}", 8)
        except OSError as exc:
            self.say(f"Could not save: {exc}")

    def cmd_view_source(self) -> None:
        tab = self.tab
        meta, raw = web.cache_load(tab.doc.req_url or tab.url)
        if raw is None and tab.doc.url != tab.url:
            meta, raw = web.cache_load(tab.doc.url)
        if raw is None:
            self.say("The source isn't cached for this page")
            return
        try:
            text = raw.decode(meta.get("charset") or "utf-8", "replace")
        except LookupError:
            text = raw.decode("utf-8", "replace")
        doc = Document("source: " + (tab.title or tab.url), "view-source:" + tab.url,
                       [web.Block("pre", False, 0, "", [web.Run(text, web.C, None)], 0)], [], "SOURCE", "text/plain", kind="source")
        self.open_doc_in_new_tab(doc)

    def cmd_clear_cookies(self) -> None:
        self.say(f"Deleted {web.cookies_clear()} cookies")

    def cmd_toggle_offline(self) -> None:
        web.CONFIG["offline"] = not web.CONFIG["offline"]
        self.say("OFFLINE — only pages saved on this device can be opened" if web.CONFIG["offline"]
                 else "Online again", 6)
        for t in self.tabs:
            if t.doc.kind == "saved":
                self.refresh_internal(t)

    def cmd_save_offline(self) -> None:
        tab = self.tab
        if tab.proc or not tab.url.startswith(("http://", "https://")):
            if tab.url.startswith(("http://", "https://")):
                self.store.queue_add(tab.url, tab.title)
                self.say("Queued — the reader will fetch it (F on the Saved page, or fetch-queue in the palette)", 6)
            else:
                self.say("Open a web page first")
            return
        ok = web.cache_pin(tab.doc.url, tab.title)
        if tab.doc.req_url and tab.doc.req_url != tab.doc.url:
            web.cache_pin(tab.doc.req_url, tab.title)
        if ok:
            self.say("● Saved for offline reading — no extra data used")
            for t in self.tabs:
                if t.doc.kind == "saved":
                    self.refresh_internal(t)
        else:
            self.say("Can't save this copy (the server forbids caching, or the page was cut short) — try reload, then M-s", 7)

    def cmd_read_later(self) -> None:
        tab = self.tab
        if tab.selected is not None and tab.selected < len(tab.doc.links) and not tab.proc and tab.doc.links[tab.selected].url:
            link = tab.doc.links[tab.selected]
            url, title = link.url, link.label
        else:
            url, title = tab.url, tab.title
        if not url.startswith(("http://", "https://")):
            self.say("Nothing to queue here")
            return
        added = self.store.queue_add(url, title)
        waiting = sum(1 for q in self.store.queue_list() if q["status"] != "done")
        self.say(f"{'Queued' if added else 'Already queued'} · {waiting} waiting · fetch them with F on the Saved page (M-v)", 6)
        for t in self.tabs:
            if t.doc.kind == "saved":
                self.refresh_internal(t)

    def cmd_fetch_queue(self) -> None:
        if web.CONFIG["offline"]:
            self.say("Offline mode is on — M-o to go online first")
            return
        if self.queue_busy:
            self.say("Already fetching the queue")
            return
        todo = [q for q in self.store.queue_list() if q["status"] in ("pending", "failed", "active")]
        if not todo:
            self.say("The queue is empty")
            return
        self.queue_busy = True
        self.say(f"Fetching {len(todo)} queued page(s)…", 10)

        def refuse_binary(resp, _ctype):
            resp.close(reusable=False)
            return web.Document("", "", [], kind="binary")

        def worker() -> None:
            done = failed = spent = 0
            for q in todo:
                if web.CONFIG["offline"]:
                    break
                self.store.queue_update(q["url"], status="active", error="")
                self._wake_dl()
                try:
                    doc = web.fetch_document(q["url"], on_binary=refuse_binary)
                    if doc.kind == "binary":
                        raise RuntimeError("not a text page")
                    ok = web.cache_pin(q["url"], doc.title)
                    if doc.url != q["url"]:
                        web.cache_pin(doc.url, doc.title)
                    if not ok:
                        raise RuntimeError("cut short or not cacheable")
                    self.store.queue_update(q["url"], status="done", title=doc.title, bytes=doc.wire)
                    done += 1
                    spent += doc.wire
                except Exception as exc:
                    self.store.queue_update(q["url"], status="failed", error=str(exc).splitlines()[0][:80])
                    failed += 1
                self._wake_dl()
            self.queue_busy = False
            self.say(f"Queue finished: {done} saved ({fmt_bytes(spent)} used), {failed} failed", 10)
            self._wake_dl()
        threading.Thread(target=worker, daemon=True).start()

    def cmd_load_more(self) -> None:
        tab = self.tab
        if tab.proc or not tab.url.startswith(("http://", "https://")):
            return
        if not tab.doc.truncated:
            self.say("This page was loaded completely")
            return
        self._navigate_reader(tab, tab.doc.req_url or tab.url, False, True, budget=max(web.CONFIG["budget"] * 4, 1 << 20))

    def cmd_set_budget(self) -> None:
        def accept(v, _e=None):
            if v.strip().isdigit() and int(v) >= 16:
                self.store.set_setting("budget_kb", int(v))
                web.CONFIG["budget"] = int(v) * 1024
                self.say(f"Each page may now use up to {v} KB")
            else:
                self.say("Enter a number of KB (16 or more)")
        self.open_prompt(Prompt("PAGE BUDGET (KB)", str(web.CONFIG["budget"] // 1024), None, accept))

    def cmd_set_session_budget(self) -> None:
        def accept(v, _e=None):
            if v.strip().isdigit():
                self.store.set_setting("session_mb", int(v))
                self.budget_warned = False
                self.say("Session warning off" if int(v) == 0 else f"You'll be warned past {v} MB this session")
            else:
                self.say("Enter a number of MB (0 turns it off)")
        self.open_prompt(Prompt("SESSION BUDGET (MB)", str(self.store.setting("session_mb") or 0), None, accept))

    def cmd_toggle_heavy_warning(self) -> None:
        on = not self.store.setting("warn_heavy")
        self.store.set_setting("warn_heavy", on)
        self.say("Will warn before starting a full-browser engine" if on else "Engine warning off")

    def cmd_copy_url(self) -> None:
        self.say("URL copied" if copy_text(self.tab.url) else "Install wl-clipboard, xclip, xsel or pbcopy to copy")

    def cmd_toggle_focus(self) -> None:
        self.focus = not self.focus
        self.store.set_setting("focus", self.focus)
        self.say("Focus mode ON — main content only" if self.focus else "Focus mode OFF — full page text")

    def cmd_list_links(self) -> None:
        tab = self.tab
        if not any(l.url for l in tab.doc.links):
            self.say("This page has no links")
            return
        entries = [{"title": l.label, "url": l.url} for l in tab.doc.links if l.url]
        doc = web.make_list_document("Links", entries)
        doc.kind = "links"
        doc.meta = [l.url for l in tab.doc.links if l.url]
        self.open_doc_in_new_tab(doc)

    def open_doc_in_new_tab(self, doc: Document) -> None:
        tab = self.new_tab(activate=False)
        tab.doc, tab.url, tab.title = doc, doc.url, doc.title
        self.goto_tab(self.tabs.index(tab))
        self._apply_active()

    # ───────────────────────── reader view ─────────────────────────
    def ensure_layout(self, tab: Tab) -> None:
        key = (tab.doc, self.vw, self.focus)
        if tab.lkey != key:
            tab.lines, tab.link_line = web.layout(tab.doc.blocks, self.vw, self.focus and tab.doc.kind == "page")
            tab.order = sorted(tab.link_line, key=lambda i: (tab.link_line[i], i))
            tab.texts = ["".join(seg[0] for seg in line) for line in tab.lines]
            tab.lkey = key
            if tab.find_term:
                self._refresh_find(tab)
        tab.scroll = max(0, min(tab.scroll, max(0, len(tab.lines) - self.page_rows)))

    def scroll_by(self, d: int) -> None:
        tab = self.tab
        tab.scroll = max(0, min(tab.scroll + d, max(0, len(tab.lines) - self.page_rows)))

    def reveal(self, row: int) -> None:
        tab = self.tab
        if not (tab.scroll <= row < tab.scroll + self.page_rows):
            tab.scroll = max(0, row - self.page_rows // 3)
            self.scroll_by(0)

    def _refresh_find(self, tab: Tab) -> None:
        term = tab.find_term.lower()
        tab.find_hits = [i for i, t in enumerate(tab.texts) if term in t.lower()]
        tab.find_i = min(tab.find_i, max(0, len(tab.find_hits) - 1))

    def find(self, term: str) -> None:
        tab = self.tab
        tab.find_term = term
        self._refresh_find(tab)
        if not tab.find_hits:
            self.say(f"No match for: {term}")
            return
        tab.find_i = next((j for j, r in enumerate(tab.find_hits) if r >= tab.scroll), 0)
        self.reveal(tab.find_hits[tab.find_i])
        self.say(f"Match {tab.find_i + 1}/{len(tab.find_hits)}")

    def find_step(self, d: int) -> None:
        tab = self.tab
        if not tab.find_term:
            self.say("Use / to search this page")
        elif not tab.find_hits:
            self.say(f"No match for: {tab.find_term}")
        else:
            tab.find_i = (tab.find_i + d) % len(tab.find_hits)
            self.reveal(tab.find_hits[tab.find_i])
            self.say(f"Match {tab.find_i + 1}/{len(tab.find_hits)}")

    def select_link(self, d: int) -> None:
        tab = self.tab
        if not tab.order:
            self.say("No links in this view")
            return
        top, bottom, rows = tab.scroll, tab.scroll + self.page_rows, tab.link_line
        if tab.selected in rows and top <= rows[tab.selected] < bottom:
            tab.selected = tab.order[(tab.order.index(tab.selected) + d) % len(tab.order)]
        elif d > 0:
            ahead = [i for i in tab.order if rows[i] >= top]
            tab.selected = ahead[0] if ahead else tab.order[0]
        else:
            behind = [i for i in tab.order if rows[i] < bottom]
            tab.selected = behind[-1] if behind else tab.order[-1]
        self.reveal(rows[tab.selected])
        link = tab.doc.links[tab.selected]
        if link.field:
            self.say(f"[{tab.selected + 1}/{len(tab.doc.links)}] form field “{link.label}” — Enter to edit / press")
        else:
            self.say(f"[{tab.selected + 1}/{len(tab.doc.links)}] {link.label[:50]} → {link.url}")

    def open_link(self, idx: int, new_tab: bool = False) -> None:
        tab = self.tab
        if not 0 <= idx < len(tab.doc.links):
            self.say("No link at that number")
            return
        if tab.doc.links[idx].field:
            self.activate_field(tab, idx)
            return
        kind = tab.doc.kind
        if kind == "downloads":
            self.open_download_file(tab.doc.meta[idx])
            return
        if kind == "feed" and tab.doc.meta and idx < len(tab.doc.meta) and isinstance(tab.doc.meta[idx], int):
            self.store.mark_feed_item_read(tab.doc.meta[idx])
            self.refresh_internal(tab)
        url = tab.doc.meta[idx] if tab.doc.meta and idx < len(tab.doc.meta) and isinstance(tab.doc.meta[idx], str) else tab.doc.links[idx].url
        internal = kind in ("history", "bookmarks", "home", "links", "saved", "feeds")
        target = self.new_tab() if (new_tab or internal) else tab
        engine = self.default_engine if internal else tab.kind
        self.open_url(target, url, engine)

    def open_selected(self, new_tab: bool = False) -> None:
        tab = self.tab
        if tab.selected is None:                  # nothing selected yet: Enter only selects, a second Enter opens
            self.select_link(1)
            return
        self.open_link(tab.selected, new_tab)

    def open_download_file(self, dl_id: int) -> None:
        row = self.store.download(dl_id)
        if not row or row["status"] != "done":
            self.say("Not finished yet")
            return
        opener = shutil.which("xdg-open") or shutil.which("open")
        if not opener:
            self.say(f"No opener found — file is at {row['path']}")
            return
        try:
            subprocess.Popen([opener, row["path"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            self.say(f"Opening {row['name']}")
        except OSError as exc:
            self.say(f"Could not open: {exc}")

    # ───────────────────────── input ─────────────────────────
    def on_stdin(self) -> None:
        try:
            data = os.read(0, 65536)
        except OSError:
            data = b""
        if not data:
            self.running = False
            return
        for key in self.kp.feed(data):
            self.handle_key(key)

    def handle_key(self, key: Key) -> None:
        self.dirty = True
        if key.name == "Mouse":
            self.handle_mouse(key)
            return
        if self.prompt:
            self.prompt_key(key)
            return
        tab, name = self.tab, key.name
        if self.leader:
            self.leader = False
            if len(name) == 1 or name in ("Left", "Right"):
                name = "M-" + name
            cmd = self.chords.get(name)
            if cmd:
                self._run(cmd)
            else:
                self.say(f"No command on leader + {key.name}")
            return
        if name == "C-\\":
            self.leader = True
            self.say("Leader: t new · w close · n/p tabs · l go · x palette · h history · d downloads · b bookmarks · m mark · e engine · q quit", 8)
            return
        cmd = self.chords.get(name)
        if cmd:
            self._run(cmd)
            return
        if self._engine_live(tab):
            self.forward_key(tab, key)
        else:
            self.reader_key(tab, key)

    def forward_key(self, tab: Tab, key: Key) -> None:
        if key.name == "Paste":
            tab.proc.write(key.raw if tab.proc.tr.child_paste else key.text.encode())
        else:
            tab.proc.write(key.raw)

    def handle_mouse(self, key: Key) -> None:
        tab = self.tab
        if self.prompt or not self._engine_live(tab) or not self.mouse_modes:
            return
        b, x, y, press = key.mouse
        ny = y - (self.page_top - 1)
        if 1 <= ny <= self.page_rows:
            tab.proc.write(f"{ESC}[<{b};{x};{ny}{'M' if press else 'm'}".encode())

    def sync_mouse(self) -> None:
        tab = self.tab
        want = ()
        if self._engine_live(tab) and not self.prompt and tab.proc.tr.wants_mouse():
            want = tuple(sorted(tab.proc.tr.mouse & {9, 1000, 1002, 1003}))
        if want == self.mouse_modes:
            return
        write(f"{ESC}[?1000l{ESC}[?1002l{ESC}[?1003l{ESC}[?1006l")
        if want:
            write("".join(f"{ESC}[?{m}h" for m in want) + f"{ESC}[?1006h")
        self.mouse_modes = want

    def reader_key(self, tab: Tab, key: Key) -> None:
        if self.hint_mode:
            self.hint_key(key)
            return
        if self.internal_key(tab, key):
            return
        cmd = self.reader_map.get(key.name)
        if cmd:
            self._run(cmd)

    def _run(self, cmd: Command) -> None:
        try:
            cmd.fn()
        except LuaError as exc:
            self.say(f"config.lua: {exc}", 8)

    def _digit_link(self, n: int) -> None:
        tab = self.tab
        if len(tab.doc.links) < 10:
            self.open_link(n - 1)
        else:
            self.open_prompt(Prompt("LINK #", str(n), None, lambda v, _e=None: v.isdigit() and self.open_link(int(v) - 1)))

    def _page(self) -> int:
        return max(1, self.page_rows - 2)

    def internal_key(self, tab: Tab, key: Key) -> bool:
        """Actions specific to history / bookmarks / downloads pages. Returns True if handled."""
        kind, n, sel = tab.doc.kind, key.name, tab.selected
        meta = tab.doc.meta
        item = meta[sel] if sel is not None and sel < len(meta) else None
        if kind == "history":
            if n == "x" and item:
                self.store.delete_history(item)
                self.refresh_internal(tab)
                self.say("Removed from history")
            elif n == "/":
                def accept(v, _e=None):
                    tab.view["q"] = v.strip()
                    tab.doc = self._build_internal("history", tab)
                    tab.scroll, tab.selected = 0, None
                self.open_prompt(Prompt("FILTER", tab.view.get("q", ""), None, accept))
            elif n == "C":
                self.cmd_clear_history()
            else:
                return False
            return True
        if kind == "googlelogin":
            login = self.google_login
            if n == "y":
                self.say("Link copied" if copy_text(tab.doc.meta[0]) else "No clipboard tool — select the link with the mouse")
            elif n == "p" and login:
                self.open_prompt(Prompt("PASTE REDIRECT URL", "", None,
                                        lambda v, _e=None: login.submit_manual(v), hint="Paste the address that failed to load, or just the code"))
            elif n == "c" and login:
                login.cancel()
                self.say("Sign-in cancelled")
            else:
                return False
            return True
        if kind == "ai":
            if n == "a":
                self.cmd_ask()
            elif n == "y":
                answers = [t for k, t in tab.view["ai"]["log"] if k == "a"]
                self.say("Answer copied" if answers and copy_text(answers[-1]) else "Nothing to copy (or no clipboard tool)")
            else:
                return False
            return True
        if kind == "saved":
            if n == "G":
                self.cmd_fetch_queue()
            elif n == "x" and isinstance(item, tuple):
                if item[0] == "saved":
                    web.cache_unpin(item[1])
                else:
                    self.store.queue_remove(item[1])
                self.refresh_internal(tab)
                self.say("Removed")
            else:
                return False
            return True
        if kind == "feed":
            if n == "r":
                self.cmd_refresh_feeds()
            elif n == "u":
                tab.view["feed_unread"] = not tab.view.get("feed_unread", False)
                self.refresh_internal(tab)
                self.say("Showing unread feed items" if tab.view["feed_unread"] else "Showing all feed items")
            elif n == "a":
                self.cmd_add_feed()
            elif n == "m":
                self.open_internal("feeds")
            elif n == "x" and isinstance(item, int):
                self.store.mark_feed_item_read(item)
                self.refresh_internal(tab)
                self.say("Marked as read")
            else:
                return False
            return True
        if kind == "feeds":
            if n == "r":
                self.cmd_refresh_feeds()
            elif n == "a":
                self.cmd_add_feed()
            elif n == "x" and isinstance(item, tuple) and item[0] == "feed-source":
                self.store.remove_feed(item[1])
                self.refresh_internal(tab)
                self.say("Feed source removed")
            else:
                return False
            return True
        if kind == "bookmarks" and n == "x" and item:
            self.store.remove_bookmark(item)
            self.refresh_internal(tab)
            self.say("Bookmark removed")
            return True
        if kind == "downloads" and item is not None:
            if n == "o":
                self.open_download_file(item)
            elif n == "c":
                self.say("Cancelling…" if self.dm.cancel(item) else "Not running")
            elif n == "r":
                self.say("Resuming…" if self.dm.retry(item) else "Nothing to retry")
            elif n == "x":
                if not self.dm.cancel(item):
                    self.store.delete_download(item)
                self.refresh_internal(tab)
            elif n == "X":
                row = self.store.download(item)
                if row and row["status"] != "active":
                    def accept(_y, row=row):
                        try:
                            os.remove(row["path"])
                        except OSError:
                            pass
                        self.store.delete_download(row["id"])
                        self.refresh_internal(tab)
                        self.say("File deleted")
                    self.open_prompt(Prompt(f"Delete {row['name']}? (y/n)", "", None, accept, kind="confirm"))
            else:
                return False
            return True
        return False

    # ───────────────────────── engine plumbing ─────────────────────────
    def pump_engine(self, tab: Tab) -> None:
        proc = tab.proc
        data = proc.read()
        if data is None:
            self._engine_exited(tab)
            return
        out = proc.tr.feed(data)
        active = tab is self.tab
        if active and out and not self.prompt:
            write(out)
        tr = proc.tr
        if tr.chrome_dirty:
            tr.chrome_dirty = False
            if active:
                self.scr.invalidate((0, 1, self.rows - 1))
                self.dirty = True
        if tr.modes_changed:
            tr.modes_changed = False
            if active:
                self.sync_mouse()
        if tr.title_changed:
            tr.title_changed = False
            if tr.title:
                tab.title = tr.title
                self.store.set_title(tab.url, tr.title)
                self.dirty = True

    def _engine_exited(self, tab: Tab) -> None:
        proc = tab.proc
        code = proc.exit_code if proc.exit_code is not None else 0
        name = tab.kind
        proc.close()
        tab.proc = None
        if code == 0 and len(self.tabs) > 1:
            self.close_tab(tab)
            return
        tab.kind = "reader"
        tab.doc = web.make_error(tab.url, f"{name} exited" + (f" with code {code}" if code else "") +
                                 ".\nIt may not be installed correctly, or it was closed.  M-e re-opens this page in another engine.")
        tab.doc.kind = "error"
        tab.scroll, tab.selected = 0, None
        if tab is self.tab:
            self._apply_active()
        self.dirty = True

    def check_redraw_timers(self) -> None:
        now = time.time()
        for t in self.tabs:
            if t.proc and t.proc.redraw_at and now >= t.proc.redraw_at:
                t.proc.finish_redraw(self.page_top, self.page_rows, self.cols)

    def on_resize(self) -> None:
        self.resize_flag = False
        self.rows, self.cols = terminal_size()
        self.scr.resize(self.rows, self.cols)
        for t in self.tabs:
            if t.proc and t.proc.exit_code is None:
                t.proc.resize(self.page_top, self.page_rows, self.cols)
        self._apply_active()

    # ───────────────────────── drawing ─────────────────────────
    def _draw_tabbar(self) -> None:
        scr, cols = self.scr, self.cols
        scr.fill(0, sid("bar"))
        x = scr.put(0, 0, f" {self.cfg.get('logo')} ", sid("bar_accent"))
        right = ""
        if self.dm.active_count():
            right += f" ⇩{self.dm.active_count()}"
        cap = int(self.store.setting("session_mb") or 0)
        right += f" ↓{fmt_bytes(web.STATS.wire)}" + (f"/{cap}M" if cap else "") + " "
        if web.CONFIG["offline"]:
            right = " OFFLINE " + right
        rx = cols - display_width(right)
        if web.CONFIG["offline"]:
            scr.put(0, rx, " OFFLINE ", sid("tab_alert"))
            scr.put(0, rx + 9, right[9:], sid("bar_dim"))
        else:
            scr.put(0, rx, right, sid("bar_dim"))
        avail = rx - x - 1
        if self.vertical_tabs:
            scr.put(0, x, "  TABS ⇅", sid("bar_dim"), max(0, avail))
            return

        def parts(i: int, t: Tab, limit: int) -> tuple:
            title = (t.title or t.url or "New tab").replace("\n", " ")
            title = title if display_width(title) <= limit else title[:max(1, limit - 1)] + "…"
            spin = (SPINNER[int(time.time() * 10) % len(SPINNER)] + " ") if t.loading else ""
            return f" {i + 1} ", BADGE[t.kind], f" {spin}{title} "

        limit = self.cfg.get("tab_title_width")
        while True:
            widths = [sum(display_width(p) for p in parts(i, t, limit)) for i, t in enumerate(self.tabs)]
            if sum(widths) <= avail or limit <= 6:
                break
            limit -= 2
        start = 0
        while start < self.active and sum(widths[start:self.active + 1]) > avail - 2:
            start += 1
        if start:
            x = scr.put(0, x, "‹", sid("bar_dim"))
        for i in range(start, len(self.tabs)):
            if x + widths[i] > rx - 1:
                scr.put(0, rx - 2, "›", sid("bar_dim"))
                break
            a, b, c = parts(i, self.tabs[i], limit)
            on = i == self.active
            x = scr.put(0, x, a, sid("tab_active" if on else "tab"))
            x = scr.put(0, x, b, sid("tab_badge_active" if on else "tab_badge"))
            x = scr.put(0, x, c, sid("tab_active" if on else "tab"))

    def _draw_vertical_tabs(self) -> None:
        if not self.vertical_tabs:
            return
        scr, width = self.scr, self.sidebar_width
        scr.fill(1, sid("bar"), 0, width)
        scr.put(1, 1, "WORKSPACES / TABS", sid("bar_accent"), width - 2)
        available = max(1, self.rows - 4)
        start = max(0, min(self.active, len(self.tabs) - available))
        for row in range(2, self.rows - 1):
            index = start + row - 2
            if index >= len(self.tabs) or row - 2 >= available:
                break
            tab = self.tabs[index]
            active = index == self.active
            style = sid("tab_active" if active else "tab")
            scr.fill(row, style, 0, width)
            title = (tab.title or tab.url or "New tab").replace("\n", " ")
            prefix = f" {index + 1:>2} "
            spinner = (SPINNER[int(time.time() * 10) % len(SPINNER)] + " ") if tab.loading else ""
            label = spinner + title
            room = max(0, width - display_width(prefix) - 1)
            if display_width(label) > room:
                label = label[:max(1, room - 1)] + "…"
            scr.put(row, 0, prefix, sid("tab_badge_active" if active else "tab_badge"), width)
            scr.put(row, display_width(prefix), label, style, room)
        scr.put(1, width, "│", sid("bar_dim"))
        for row in range(2, self.rows - 1):
            scr.put(row, width, "│", sid("bar_dim"))

    def _draw_omnibox(self) -> None:
        scr, tab = self.scr, self.tab
        # In vertical-tab mode the sidebar owns the left part of row 1. Keep
        # the omnibox entirely inside the page column instead of drawing its
        # label/URL underneath the sidebar (the sidebar is painted later).
        left = self.page_left if self.vertical_tabs else 1
        scr.fill(1, sid("omni"), left if self.vertical_tabs else 0)
        p = self.prompt
        if p:
            badge = f" [{BADGE[p.engine]}]" if p.engine else ""
            prefix = f"{p.label}{badge} ›"
            x0 = left + display_width(prefix) + 1
            scr.put(1, left, prefix, sid("omni_accent"), max(0, self.cols - left - 1))
            shown = "•" * len(p.text) if p.mask else p.text
            scr.put(1, x0, shown, sid("omni"), max(0, self.cols - x0 - 1))
            self._caret = (1, min(self.cols - 1, x0 + display_width(shown[:p.cur])))
            return
        url = tab.url
        mark = "★" if self.store.is_bookmarked(url) else ("▣" if url.startswith("https://") else "▢" if url.startswith("http://") else "⌁")
        scr.put(1, left, mark, sid("omni_accent"))
        right = BADGE_NAME[tab.kind] + (" · HEAVY" if tab.kind != "reader" else "") + \
            (" · FOCUS" if tab.kind == "reader" and self.focus and tab.doc.kind == "page" else "")
        if tab.info and tab.kind == "reader":
            right += f" · {tab.info}"
        # Reserve the right-hand status label first, then clip the URL to the
        # remaining main-pane width. This keeps both fields readable at narrow
        # terminal sizes and in vertical sidebar mode.
        rw = min(display_width(right) + 2, max(0, self.cols - left - 1))
        right_x = self.cols - rw
        scr.put(1, right_x, right, sid("omni_dim"), rw)
        url_x = left + 2
        scr.put(1, url_x, url, sid("omni"), max(0, right_x - url_x - 1))

    def _draw_status(self) -> None:
        scr, y = self.scr, self.rows - 1
        scr.fill(y, sid("status"))
        if self.prompt and self.prompt.hint:
            text, style = self.prompt.hint, "status"
        elif self.msg and time.time() < self.msg_until:
            text, style = self.msg, "status_msg"
        else:
            text, style = ("M-x commands · M-l go · M-s save offline · M-o offline mode · M-v saved" if self.cfg.get("status_hints") else ""), "status"
        scr.put(y, 1, text, sid(style), self.cols - 14)
        tab = self.tab
        if tab.kind == "reader" and self.cfg.get("status_hints") and web.CONFIG.get("adblock", True):
            scr.put(y, max(1, self.cols - 25), " ⛨ ADBLOCK ON ", sid("status_accent"), 18)
        if tab.kind == "reader" and tab.lines:
            maxs = max(0, len(tab.lines) - self.page_rows)
            pct = 100 if not maxs else int(tab.scroll / maxs * 100)
            scr.put(y, self.cols - 6, f"{pct:3d}% ", sid("status"))
        if self.leader:
            scr.put(y, self.cols - 14, " LEADER ", sid("status_accent"))

    def _draw_page(self, tab: Tab) -> None:
        self.ensure_layout(tab)
        scr = self.scr
        sel = tab.selected
        term = tab.find_term.lower()
        cur_hit = tab.find_hits[tab.find_i] if tab.find_hits else -1
        for i in range(self.page_rows):
            row = tab.scroll + i
            if row >= len(tab.lines):
                break
            y, x = 2 + i, self.page_left
            first_x = {}
            for text, style, link in tab.lines[row]:
                name = "active" if (link is not None and link == sel) else STYLE_KEY[style]
                if link is not None and link not in first_x:
                    first_x[link] = x
                x = scr.put(y, x, text, sid(name), self.cols - x - 1)
            if self.hint_mode:
                for lk, xpos in first_x.items():
                    label = self.hint_mode["rev"].get(lk)
                    if label and label.startswith(self.hint_mode["typed"]) and tab.link_line.get(lk) == row:
                        scr.put(y, xpos, label, sid("hint"))
            if term and row in tab.find_hits:
                joined, low = tab.texts[row], tab.texts[row].lower()
                if len(low) == len(joined):
                    pos = low.find(term)
                    while pos >= 0:
                        scr.put(y, self.page_left + display_width(joined[:pos]), joined[pos:pos + len(term)], sid("match"))
                        pos = low.find(term, pos + len(term))
                if row == cur_hit:
                    scr.put(y, 0, "▶", sid("accent"))

    def _overlay_rows(self) -> set:
        p = self.prompt
        return set(range(2, 2 + len(p.items))) if p and p.items else set()

    def _draw_overlay(self) -> None:
        p, scr = self.prompt, self.scr
        for i, (title, detail, _value) in enumerate(p.items):
            y, on = 2 + i, i == p.sel
            scr.fill(y, sid("pop_sel" if on else "pop"))
            half = max(10, self.cols // 2)
            x = scr.put(y, 2, title, sid("pop_sel" if on else "pop"), half - 2)
            scr.put(y, half + 1, detail, sid("pop_sel" if on else "pop_dim"), self.cols - half - 2)

    def render(self) -> None:
        tab, scr = self.tab, self.scr
        theme_key = (id(tab.doc), self.cfg.theme_preset, self.cfg.truecolor)
        if theme_key != self._active_theme_doc:
            defs = self.cfg.theme_defs()
            defs.update(tab.doc.css_theme if web.CONFIG.get("reader_css", True) else {})
            apply_theme(defs, self.cfg.truecolor or bool(self.cfg.get("truecolor")))
            scr.invalidate()
            self._active_theme_doc = theme_key
        if tab.doc.kind == "ai" and tab.view.get("ai", {}).get("revealing"):
            thread = tab.view["ai"]
            now = time.monotonic()
            shown = min(len(thread.get("reveal_text", "")), int((now - thread.get("reveal_started", now)) * 95))
            if shown != thread.get("reveal_shown", 0):
                thread["reveal_shown"] = shown
                self._refresh_ai(tab)
                tab.lkey = ()
                self.dirty = True
            if shown >= len(thread.get("reveal_text", "")):
                full = thread.get("reveal_text", "")
                if thread.get("log") and thread["log"][-1][0] == "a":
                    thread["log"][-1] = ("a", full)
                thread["revealing"] = False
                tab.loading = False
                self._refresh_ai(tab)
                tab.lkey = ()
        if self.rows < MIN_ROWS or self.cols < MIN_COLS:
            scr.owned = set()
            scr.begin()
            scr.put(0, 0, "Ryoser: terminal too small", sid("accent"))
            write(scr.render())
            return
        live = self._engine_live(tab)
        overlay = self._overlay_rows()
        scr.owned = (set(range(2, self.rows - 1)) - overlay - self.overlay_prev) if live else set()
        scr.begin()
        self._caret = None
        self._draw_tabbar()
        self._draw_omnibox()
        self._draw_status()
        if not live:
            self._draw_page(tab)
            self._draw_vertical_tabs()
            if tab.doc.kind == "ai" and tab.view.get("ai", {}).get("pending"):
                frame = int(time.monotonic() * 10) % len(SPINNER)
                shimmer = "▰" * (frame % 5 + 1) + "▱" * (5 - (frame % 5 + 1))
                scr.fill(2, sid("bar"), self.page_left, min(self.cols, self.page_left + self.vw))
                ai_thread = tab.view.get("ai", {})
                phase = "RECEIVING" if ai_thread.get("streaming") else "THINKING"
                scr.put(2, self.page_left, f" ✦ ARC AI  {SPINNER[frame]}  {phase}  {shimmer}", sid("bar_accent"), self.vw)
        if self.prompt:
            self._draw_overlay()
        out = scr.render(wrap=live)
        if self.prompt and self._caret:
            y, x = self._caret
            out += f"{ESC}[?6l{ESC}[{y + 1};{x + 1}H{ESC}[?25h"
            self.cursor_shown = True
        elif self.cursor_shown:
            out += f"{ESC}[?25l"
            self.cursor_shown = False
        title = f"Ryoser — {tab.title}" if tab.title else "Ryoser"
        if title != self.last_title:
            out += f"{ESC}]2;{title}\x07"
            self.last_title = title
        self.overlay_prev = overlay
        write(out)

    # ───────────────────────── main loop ─────────────────────────
    def run(self) -> None:
        signal.signal(signal.SIGWINCH, lambda *_: (setattr(self, "resize_flag", True), self._wake()))
        try:
            with RawTerminal():
                self._apply_active()
                while self.running:
                    if self.resize_flag:
                        self.on_resize()
                    self.poll_jobs()
                    self.refresh_downloads()
                    self.check_redraw_timers()
                    if self.msg and time.time() >= self.msg_until and self.msg:
                        self.msg = ""
                        self.dirty = True
                    animating = any(t.loading for t in self.tabs)
                    if self.dirty or animating:
                        self.dirty = False
                        self.render()
                    fds = [0, self.wake_r] + [t.proc.fd for t in self.tabs if t.proc and t.proc.exit_code is None]
                    timeout = 0.1 if animating else 0.5
                    try:
                        ready, _, _ = select.select(fds, [], [], timeout)
                    except (InterruptedError, ValueError):
                        continue
                    for fd in ready:
                        if fd == 0:
                            self.on_stdin()
                        elif fd == self.wake_r:
                            try:
                                os.read(self.wake_r, 4096)
                            except OSError:
                                pass
                            self.dirty = True
                        else:
                            tab = next((t for t in self.tabs if t.proc and t.proc.fd == fd), None)
                            if tab:
                                self.pump_engine(tab)
        finally:
            self._save_session()
            web.cookies_save(force=True)
            for t in self.tabs:
                if t.proc:
                    t.proc.close()
            for dl_id in list(self.dm.live):
                self.dm.cancel(dl_id)
            time.sleep(0.05)
            self.store.close()


BADGE_NAME = {"reader": "READER", "carbonyl": "CARBONYL", "browsh": "BROWSH"}


def copy_text(text: str) -> bool:
    for command in (("wl-copy",), ("xclip", "-selection", "clipboard"), ("xsel", "--clipboard", "--input"), ("pbcopy",)):
        if shutil.which(command[0]):
            try:
                subprocess.run(command, input=text.encode(), check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=2)
                return True
            except (OSError, subprocess.SubprocessError):
                pass
    return False
