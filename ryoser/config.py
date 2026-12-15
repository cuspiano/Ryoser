"""ryoser.config — load ~/.config/ryoser/config.lua and expose it to the rest of Ryoser."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Optional

from . import luacfg
from .luacfg import LuaError, LuaFunction, LuaTable

VERSION = "0.9.1"


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "ryoser"


def config_path() -> Path:
    env = os.environ.get("RYOSER_CONFIG")
    return Path(env).expanduser() if env else config_dir() / "config.lua"


# name: (type, default, description)  — type is a python type or a tuple of allowed strings
# Backward-compatible option spellings used by Ryoser 0.7 builds.
OPTION_ALIASES = {
    "tabs_layout": "tab_layout",
    "sidebar_width": "tab_sidebar_width",
    "css_frame": "reader_css",
}

OPTIONS: dict = {
    "engine": (("reader", "carbonyl", "browsh"), "reader", "engine for new tabs"),
    "focus": (bool, True, "reader focus mode: main content only"),
    "budget_kb": (int, 256, "max compressed KB fetched per page"),
    "session_mb": (int, 0, "warn when a session passes N MB (0 = off)"),
    "downloads_dir": (str, "", "downloads folder (empty = ~/Downloads/ryoser)"),
    "warn_heavy": (bool, True, "confirm before starting Carbonyl / Browsh"),
    "content_width": (int, 100, "max text width of reader pages"),
    "margin": (int, 2, "left margin of reader pages"),
    "logo": (str, "力 RYOSER", "text at the left of the tab bar"),
    "tab_title_width": (int, 24, "max characters of a tab title"),
    "show_badges": (bool, True, "show the R / C / B engine badge on tabs"),
    "status_hints": (bool, True, "show key hints in the status line"),
    "hint_chars": (str, "asdfghjklqwertyuiopzxcvbnm", "letters used for link hints"),
    "user_agent": (str, "", "override the User-Agent (empty = Ryoser/x.y)"),
    "accept_language": (str, "en", "Accept-Language header, e.g. \"fa,en;q=0.8\""),
    "cookies": (("persistent", "session", "off"), "persistent", "cookie handling"),
    "restore_session": (("lazy", "off"), "lazy", "re-open last session's tabs (loaded when you visit them)"),
    "submit_on_enter": (bool, True, "submit a one-field form (e.g. a search box) right after editing it"),
    "truecolor": (bool, False, "use 24-bit colours for #rrggbb theme values"),
    "page_cache": (bool, True, "keep fetched pages in the on-disk cache"),
    "reader_css": (bool, True, "fetch a small, bounded set of CSS stylesheets and adapt their visual design"),
    "adblock": (bool, True, "hide high-confidence ad and tracker containers in reader pages"),
    "tab_layout": (("horizontal", "vertical"), "horizontal", "tab strip orientation"),
    "tab_sidebar_width": (int, 24, "width of the vertical tab sidebar (when enabled)"),
}

# keys of ryoser.opt that are stored settings (config.lua wins over the stored value)
STORE_KEYS = ("engine", "focus", "budget_kb", "session_mb", "downloads_dir", "warn_heavy")

# ───────────────────────────── theme presets ─────────────────────────────
# style: (fg, bg, flags)   fg/bg: 0-255, (r,g,b) or None   flags: "1" bold "2" dim "3" italic "4" underline "7" reverse
RYOKU = {
    "text": (223, None, ""), "bold": (223, None, "1"), "accent": (167, None, "1"), "link": (109, None, "4"),
    "code": (180, None, ""), "dim": (244, None, ""), "active": (250, None, "7"), "match": (167, None, "1;7"),
    "good": (108, None, ""), "bad": (203, None, "1"), "hint": (234, 215, "1"), "field": (180, None, ""),
    "bar": (223, 234, ""), "bar_dim": (244, 234, ""), "bar_accent": (167, 234, "1"),
    "tab": (244, 236, ""), "tab_badge": (109, 236, ""), "tab_active": (234, 167, "1"), "tab_badge_active": (234, 167, ""),
    "tab_alert": (203, 236, "1"),
    "omni": (223, 235, ""), "omni_dim": (244, 235, ""), "omni_accent": (167, 235, "1"), "omni_good": (108, 235, ""),
    "status": (244, 234, ""), "status_msg": (223, 234, ""), "status_accent": (167, 234, "1"),
    "pop": (223, 236, ""), "pop_dim": (244, 236, ""), "pop_sel": (234, 167, "1"), "pop_head": (167, 236, "1"),
}
MONO = {k: (None, None, f) for k, f in {
    "text": "", "bold": "1", "accent": "1", "link": "4", "code": "", "dim": "2", "active": "7", "match": "1;7",
    "good": "", "bad": "1", "hint": "7;1", "field": "4", "bar": "7", "bar_dim": "7;2", "bar_accent": "7;1",
    "tab": "2", "tab_badge": "2", "tab_active": "7;1", "tab_badge_active": "7", "tab_alert": "1",
    "omni": "", "omni_dim": "2", "omni_accent": "1", "omni_good": "", "status": "7;2", "status_msg": "7",
    "status_accent": "7;1", "pop": "", "pop_dim": "2", "pop_sel": "7;1", "pop_head": "1"}.items()}
_P = 230   # paper background
PAPER = {
    "text": (235, _P, ""), "bold": (235, _P, "1"), "accent": (124, _P, "1"), "link": (24, _P, "4"),
    "code": (94, _P, ""), "dim": (244, _P, ""), "active": (230, 24, "1"), "match": (230, 124, "1"),
    "good": (22, _P, ""), "bad": (160, _P, "1"), "hint": (230, 124, "1"), "field": (94, _P, ""),
    "bar": (235, 253, ""), "bar_dim": (244, 253, ""), "bar_accent": (124, 253, "1"),
    "tab": (240, 254, ""), "tab_badge": (24, 254, ""), "tab_active": (230, 124, "1"), "tab_badge_active": (230, 124, ""),
    "tab_alert": (160, 254, "1"),
    "omni": (235, 255, ""), "omni_dim": (244, 255, ""), "omni_accent": (124, 255, "1"), "omni_good": (22, 255, ""),
    "status": (244, 253, ""), "status_msg": (235, 253, ""), "status_accent": (124, 253, "1"),
    "pop": (235, 254, ""), "pop_dim": (244, 254, ""), "pop_sel": (230, 124, "1"), "pop_head": (124, 254, "1"),
}
NIGHT = {
    "text": (252, None, ""), "bold": (255, None, "1"), "accent": (111, None, "1"), "link": (80, None, "4"),
    "code": (186, None, ""), "dim": (245, None, ""), "active": (250, None, "7"), "match": (111, None, "1;7"),
    "good": (114, None, ""), "bad": (210, None, "1"), "hint": (233, 186, "1"), "field": (186, None, ""),
    "bar": (252, 233, ""), "bar_dim": (245, 233, ""), "bar_accent": (111, 233, "1"),
    "tab": (245, 235, ""), "tab_badge": (80, 235, ""), "tab_active": (233, 111, "1"), "tab_badge_active": (233, 111, ""),
    "tab_alert": (210, 235, "1"),
    "omni": (252, 234, ""), "omni_dim": (245, 234, ""), "omni_accent": (111, 234, "1"), "omni_good": (114, 234, ""),
    "status": (245, 233, ""), "status_msg": (252, 233, ""), "status_accent": (111, 233, "1"),
    "pop": (252, 235, ""), "pop_dim": (245, 235, ""), "pop_sel": (233, 111, "1"), "pop_head": (111, 235, "1"),
}
# CSS-derived reader roles are separate from the user's global theme. Keep a
# coherent fallback in every preset when a site does not define a given role.
_SITE_PALETTES = {
    "ryoku": {
        "site_text": (223, None, ""), "site_heading": (167, None, "1"),
        "site_link": (109, None, "4"), "site_muted": (244, None, "2"),
        "site_code": (180, None, ""), "site_panel": (223, None, ""),
        "site_border": (244, None, ""),
    },
    "night": {
        "site_text": (252, None, ""), "site_heading": (111, None, "1"),
        "site_link": (80, None, "4"), "site_muted": (245, None, "2"),
        "site_code": (186, None, ""), "site_panel": (252, None, ""),
        "site_border": (245, None, ""),
    },
    "paper": {
        "site_text": (235, _P, ""), "site_heading": (124, _P, "1"),
        "site_link": (24, _P, "4"), "site_muted": (244, _P, "2"),
        "site_code": (94, _P, ""), "site_panel": (235, _P, ""),
        "site_border": (244, _P, ""),
    },
    "mono": {
        "site_text": (None, None, ""), "site_heading": (None, None, "1"),
        "site_link": (None, None, "4"), "site_muted": (None, None, "2"),
        "site_code": (None, None, ""), "site_panel": (None, None, ""),
        "site_border": (None, None, "2"),
    },
}
PRESETS = {"ryoku": RYOKU, "mono": MONO, "paper": PAPER, "night": NIGHT}
for _preset_name, _site_styles in _SITE_PALETTES.items():
    PRESETS[_preset_name].update(_site_styles)

COLOR_NAMES = {"black": 0, "red": 1, "green": 2, "yellow": 3, "blue": 4, "magenta": 5, "cyan": 6, "white": 7,
               "bright_black": 8, "bright_red": 9, "bright_green": 10, "bright_yellow": 11, "bright_blue": 12,
               "bright_magenta": 13, "bright_cyan": 14, "bright_white": 15}
FLAG_CODES = {"bold": "1", "dim": "2", "italic": "3", "underline": "4", "reverse": "7"}


def parse_color(v):
    """int 0-255 | "#rrggbb" | colour name | "default" → int, (r,g,b) or None. Raises ValueError."""
    if v is None or v is False:
        return None
    if isinstance(v, bool):
        raise ValueError("bad colour")
    if isinstance(v, (int, float)):
        if 0 <= int(v) <= 255:
            return int(v)
        raise ValueError(f"colour index {v} out of range 0-255")
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("default", "none", ""):
            return None
        if s in COLOR_NAMES:
            return COLOR_NAMES[s]
        m = re.fullmatch(r"#([0-9a-f]{6})", s)
        if m:
            h = m.group(1)
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    raise ValueError(f"unknown colour {v!r}")


def parse_style(spec, base: tuple) -> tuple:
    """Merge a Lua style table ({fg=,bg=,bold=,...}) over a base (fg, bg, flags)."""
    if not isinstance(spec, dict):
        raise ValueError("a style must be a table like { fg = \"#d7502f\", bold = true }")
    fg, bg, flags = base
    if "fg" in spec:
        fg = parse_color(spec["fg"])
    if "bg" in spec:
        bg = parse_color(spec["bg"])
    if any(k in spec for k in FLAG_CODES):
        codes = {c for c in flags.split(";") if c}
        for name, code in FLAG_CODES.items():
            if name in spec:
                (codes.add if spec[name] else codes.discard)(code)
        flags = ";".join(sorted(codes))
    return (fg, bg, flags)


DEFAULT_TEMPLATE = r'''-- Ryoser configuration (Lua).   Reload with  M-x → reload-config
-- Everything here is optional. Lines starting with -- are comments.
-- Docs: Lua subset — tables, functions, if/while/for, string/table/math, os.getenv. No io/require.

------------------------------------------------------------------------
-- Behaviour and layout
------------------------------------------------------------------------
-- ryoser.opt.engine          = "reader"      -- reader | carbonyl | browsh
-- ryoser.opt.focus           = true          -- main content only (hides nav/footer)
-- ryoser.opt.budget_kb       = 256           -- max data per page
-- ryoser.opt.session_mb      = 0             -- warn past N MB per session (0 = off)
-- ryoser.opt.downloads_dir   = os.getenv("HOME") .. "/Downloads/ryoser"
-- ryoser.opt.accept_language = "fa,en;q=0.8"
-- ryoser.opt.cookies         = "persistent"  -- persistent | session | off
-- ryoser.opt.restore_session = "lazy"        -- lazy | off

-- Look:
-- ryoser.opt.content_width   = 80            -- narrower text column
-- ryoser.opt.margin          = 4
-- ryoser.opt.logo            = "力 RYOSER"
-- ryoser.opt.tab_title_width = 20
-- ryoser.opt.show_badges     = true
-- ryoser.opt.status_hints    = false
-- ryoser.opt.reader_css      = true          -- CSS colours, typography and bordered panels in the CLI reader
-- ryoser.opt.adblock         = true          -- hide built-in ad / tracker containers
-- ryoser.opt.tab_layout      = "horizontal" -- horizontal | vertical
-- ryoser.opt.tab_sidebar_width = 24          -- 14..48 columns in vertical mode

------------------------------------------------------------------------
-- Theme.  Presets: ryoku (default) | night | paper | mono
-- Colours: 0-255, "#rrggbb", or a name ("red", "bright_blue", "default").
-- Styles: text bold accent link code dim active match good bad hint field
--         bar bar_dim bar_accent tab tab_badge tab_active tab_badge_active tab_alert
--         omni omni_dim omni_accent omni_good status status_msg status_accent
--         pop pop_dim pop_sel pop_head
--         site_text site_heading site_link site_code site_muted site_panel site_border
------------------------------------------------------------------------
-- ryoser.theme.preset = "night"
-- ryoser.theme.truecolor = false              -- true: exact #rrggbb on 24-bit terminals
-- ryoser.theme.accent     = { fg = "#e0643c", bold = true }
-- ryoser.theme.tab_active = { fg = 234, bg = "#e0643c", bold = true }
-- ryoser.theme.link       = { fg = "cyan", underline = true }

------------------------------------------------------------------------
-- Search shortcuts: type  "w cats"  in the address bar.
------------------------------------------------------------------------
-- ryoser.search.default = "https://html.duckduckgo.com/html/?q=%s"
-- ryoser.search.engines.w  = "https://en.wikipedia.org/w/index.php?search=%s"
-- ryoser.search.engines.fa = "https://fa.wikipedia.org/w/index.php?search=%s"

------------------------------------------------------------------------
-- RSS / Atom feeds. You can also add feeds interactively with M-x feed-add.
------------------------------------------------------------------------
-- ryoser.rss.auto_discover = true
-- ryoser.rss.feeds = {
--   "https://example.com/feed.xml",
--   "https://example.org/atom.xml",
-- }

------------------------------------------------------------------------
-- Keys.  Global chords work in every tab; reader keys only in reader tabs.
-- Commands are listed by  M-x  (the palette).
------------------------------------------------------------------------
-- ryoser.bind("M-g", "open")
-- ryoser.unbind("M-e")
-- ryoser.bind_reader("x", "close-tab")
-- ryoser.bind_reader("J", "page-down")

-- Your own commands (shown in the palette) and key targets can be Lua functions:
-- ryoser.command("wiki-fa", "Search Persian Wikipedia", function()
--   ryoser.prompt("fa.wikipedia", "", function(text)
--     ryoser.open("https://fa.wikipedia.org/w/index.php?search=" .. ryoser.urlencode(text))
--   end)
-- end)
-- ryoser.bind("M-k", "wiki-fa")

------------------------------------------------------------------------
-- AI assistant: ask about the page you are reading.  M-i = ask, M-I = summarize
-- provider: "anthropic" or "openai" (any OpenAI-compatible API: OpenAI, OpenRouter, Ollama, ...)
-- Keep the key out of this file if you share it: use an environment variable.
------------------------------------------------------------------------
-- ryoser.ai.provider  = "anthropic"
-- ryoser.ai.api_key   = os.getenv("ANTHROPIC_API_KEY")
-- ryoser.ai.model     = "claude-sonnet-5-5"
-- ryoser.ai.language  = "fa"                  -- answer in this language (empty = same as the question)
-- ryoser.ai.max_chars = 12000                 -- page text sent per question (saves data and tokens)
-- ryoser.ai.max_tokens = 1024
-- -- OpenAI-compatible example:
-- -- ryoser.ai.provider = "openai"
-- -- ryoser.ai.base_url = "https://api.openai.com/v1"
-- -- ryoser.ai.api_key  = os.getenv("OPENAI_API_KEY")
-- -- ryoser.ai.model    = "your-model-name"

------------------------------------------------------------------------
-- Google (Gmail / Drive / Calendar, read-only) through OAuth — not the google.com login page.
-- Create an OAuth client of type "Desktop app" at console.cloud.google.com → APIs & Services → Credentials,
-- enable the Gmail, Drive and Calendar APIs, then:
------------------------------------------------------------------------
-- ryoser.google.client_id     = os.getenv("GOOGLE_CLIENT_ID")
-- ryoser.google.client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
-- ryoser.google.scopes = { "gmail", "drive", "calendar" }   -- which services to ask for
'''


class Config:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else config_path()
        self.exists = False
        self.errors: list = []
        self.messages: list = []
        self.opt: dict = {}
        self.theme_preset = "ryoku"
        self.theme_overrides: dict = {}
        self.truecolor = False
        self.binds: list = []          # (key, target, reader: bool)
        self.unbinds: list = []        # (key, reader: bool)
        self.commands: list = []       # (name, desc, fn)
        self.search_default = ""
        self.search_engines: dict = {}
        self.ai: dict = {}
        self.google: dict = {}
        self.rss_feeds: list[str] = []
        self.rss_feed_entries: list[dict] = []
        self.feeds: list[dict] = []  # legacy 0.7 public attribute, retained for extensions/tests
        self.rss_auto_discover = True
        self.adblock_domains: list[str] = []
        self.adblock_keywords: list[str] = []
        self.host: Optional[Callable] = None     # shell sets this: host(action, *args)
        self.interp: Optional[luacfg.Interpreter] = None

    # ── values ──
    def get(self, key: str):
        canonical = OPTION_ALIASES.get(key, key)
        return self.opt[canonical] if canonical in self.opt else OPTIONS[canonical][1]

    def explicit(self, key: str) -> bool:
        return OPTION_ALIASES.get(key, key) in self.opt

    # ── loading ──
    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Config":
        cfg = cls(path)
        if not cfg.path.exists():
            return cfg
        cfg.exists = True
        try:
            src = cfg.path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            cfg.errors.append(f"cannot read {cfg.path}: {exc}")
            return cfg
        it = luacfg.Interpreter(cfg.path.name)
        cfg.interp = it
        ryoser = cfg._build_api(it)
        it.set_global("ryoser", ryoser)
        try:
            it.run(src, cfg.path.name)
        except LuaError as exc:
            cfg.errors.append(str(exc))
        cfg.messages = list(it.printed)
        cfg._collect(ryoser)
        return cfg

    def _build_api(self, it: luacfg.Interpreter) -> LuaTable:
        cfg = self

        def bind(key=None, target=None, *_):
            if not isinstance(key, str) or not (isinstance(target, str) or callable(target)):
                raise LuaError("ryoser.bind(key, command_name_or_function)")
            cfg.binds.append((key, target, False))

        def bind_reader(key=None, target=None, *_):
            if not isinstance(key, str) or not (isinstance(target, str) or callable(target)):
                raise LuaError("ryoser.bind_reader(key, command_name_or_function)")
            cfg.binds.append((key, target, True))

        def unbind(key=None, *_):
            cfg.unbinds.append((str(key), False))

        def unbind_reader(key=None, *_):
            cfg.unbinds.append((str(key), True))

        def command(name=None, desc="", fn=None, *_):
            if not isinstance(name, str) or not callable(fn):
                raise LuaError("ryoser.command(name, description, function)")
            cfg.commands.append((name, str(desc), fn))

        def host(action):
            def call(*args):
                if cfg.host is None:
                    raise LuaError(f"ryoser.{action}() can only be used inside a function that runs after startup")
                return cfg.host(action, *args)
            return call

        def urlencode(s=""):
            from urllib.parse import quote_plus
            return quote_plus(str(s))

        api = LuaTable({
            "version": VERSION, "bind": bind, "bind_reader": bind_reader, "unbind": unbind,
            "unbind_reader": unbind_reader, "command": command, "urlencode": urlencode,
            "config_dir": str(config_dir()),
            "open": host("open"), "notify": host("notify"), "run": host("run"), "prompt": host("prompt"),
            "current_url": host("current_url"), "current_title": host("current_title"),
            "opt": LuaTable(), "theme": LuaTable(), "search": LuaTable({"engines": LuaTable()}),
            "ai": LuaTable(), "google": LuaTable(), "rss": LuaTable(),
            # Legacy 0.7 configuration namespaces; kept so existing config.lua files load.
            "adblock": LuaTable({"domains": LuaTable(), "keywords": LuaTable()}),
            "feeds": LuaTable(),
        })
        return api

    def _collect(self, ryoser: LuaTable) -> None:
        def table(name) -> dict:
            t = ryoser.get(name)
            return t.to_py() if isinstance(t, LuaTable) else {}

        def plain(v):
            return v if isinstance(v, dict) else {}

        opt_values = dict(plain(table("opt")))
        # Old keys map into the newer canonical settings. Explicit new keys win.
        for old_key, new_key in OPTION_ALIASES.items():
            if old_key in opt_values:
                opt_values.setdefault(new_key, opt_values[old_key])
                del opt_values[old_key]
        for key, value in opt_values.items():
            if key not in OPTIONS:
                self.errors.append(f"ryoser.opt.{key}: unknown option (see the template: ryoser --init-config)")
                continue
            kind, default, _ = OPTIONS[key]
            if isinstance(kind, tuple):
                if value not in kind:
                    self.errors.append(f"ryoser.opt.{key}: must be one of {', '.join(kind)}")
                    continue
            elif kind is int:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    self.errors.append(f"ryoser.opt.{key}: must be a number")
                    continue
                value = int(value)
            elif kind is bool:
                if not isinstance(value, bool):
                    self.errors.append(f"ryoser.opt.{key}: must be true or false")
                    continue
            elif not isinstance(value, str):
                self.errors.append(f"ryoser.opt.{key}: must be a string")
                continue
            self.opt[key] = value
        for key, lo, hi in (("content_width", 40, 300), ("margin", 0, 40), ("tab_title_width", 6, 80),
                            ("tab_sidebar_width", 14, 48), ("budget_kb", 16, 100000), ("session_mb", 0, 100000)):
            if key in self.opt and not lo <= self.opt[key] <= hi:
                self.errors.append(f"ryoser.opt.{key}: must be between {lo} and {hi}")
                del self.opt[key]
        if self.opt.get("hint_chars") is not None and len(set(self.opt["hint_chars"])) < 4:
            self.errors.append("ryoser.opt.hint_chars: needs at least 4 different letters")
            del self.opt["hint_chars"]

        theme = table("theme")
        theme = theme if isinstance(theme, dict) else {}
        preset = theme.pop("preset", "ryoku")
        if preset not in PRESETS:
            self.errors.append(f"ryoser.theme.preset: unknown preset {preset!r} (use {', '.join(PRESETS)})")
            preset = "ryoku"
        self.theme_preset = preset
        self.truecolor = bool(theme.pop("truecolor", self.opt.get("truecolor", False)))
        for name, spec in theme.items():
            if name not in RYOKU:
                self.errors.append(f"ryoser.theme.{name}: unknown style name")
                continue
            try:
                parse_style(spec, (None, None, ""))
            except ValueError as exc:
                self.errors.append(f"ryoser.theme.{name}: {exc}")
                continue
            self.theme_overrides[name] = spec

        search = table("search")
        search = search if isinstance(search, dict) else {}
        default = search.get("default", "")
        if default:
            if isinstance(default, str) and "%s" in default:
                self.search_default = default
            else:
                self.errors.append("ryoser.search.default: must be a URL containing %s")
        engines = search.get("engines", {})
        for k, v in (engines.items() if isinstance(engines, dict) else []):
            if isinstance(v, str) and "%s" in v and re.fullmatch(r"[\w-]+", str(k)):
                self.search_engines[str(k)] = v
            else:
                self.errors.append(f"ryoser.search.engines.{k}: must be a URL containing %s")
        self.ai = {k: v for k, v in plain(table("ai")).items() if v is not None}
        self.google = {k: v for k, v in plain(table("google")).items() if v is not None}
        rss = plain(table("rss"))
        feeds = rss.get("feeds", [])
        if isinstance(feeds, list):
            for entry in feeds[:100]:
                if isinstance(entry, str):
                    url, title = entry, ""
                elif isinstance(entry, dict):
                    url, title = str(entry.get("url") or ""), str(entry.get("name") or entry.get("title") or "")
                else:
                    url, title = "", ""
                if url.startswith(("http://", "https://")) and len(url) <= 2048:
                    self.rss_feeds.append(url)
                    self.rss_feed_entries.append({"url": url, "title": title[:240], "space": "General"})
                else:
                    self.errors.append("ryoser.rss.feeds: every entry must be an HTTP(S) URL or {name, url} table")
        elif feeds:
            self.errors.append("ryoser.rss.feeds: expected a list of HTTP(S) URLs")
        # Legacy syntax: ryoser.feeds = { { name = ..., url = ... } }
        legacy_feeds = table("feeds")
        if isinstance(legacy_feeds, list):
            for entry in legacy_feeds[:100]:
                if not isinstance(entry, dict):
                    continue
                url = str(entry.get("url") or "")
                title = str(entry.get("name") or entry.get("title") or "")
                space = str(entry.get("space") or "General")[:80]
                if url.startswith(("http://", "https://")) and len(url) <= 2048:
                    legacy_record = {"name": title[:240], "url": url, "space": space}
                    self.feeds.append(legacy_record)
                    if url not in self.rss_feeds:
                        self.rss_feeds.append(url)
                        self.rss_feed_entries.append({"url": url, "title": title[:240], "space": space})
                else:
                    self.errors.append("ryoser.feeds: each entry needs an HTTP(S) url")
        legacy_adblock = plain(table("adblock"))
        for key, target in (("domains", self.adblock_domains), ("keywords", self.adblock_keywords)):
            values = legacy_adblock.get(key, [])
            if isinstance(values, list):
                target.extend(str(v).strip()[:180] for v in values if str(v).strip())
        auto = rss.get("auto_discover", True)
        if isinstance(auto, bool):
            self.rss_auto_discover = auto
        else:
            self.errors.append("ryoser.rss.auto_discover: must be true or false")

    # ── theme ──
    def theme_defs(self) -> dict:
        defs = dict(PRESETS[self.theme_preset])
        for name, spec in self.theme_overrides.items():
            try:
                defs[name] = parse_style(spec, defs[name])
            except ValueError:
                pass
        return defs

    def summary(self) -> list:
        """Human-readable lines for the ryoser://config page."""
        rows = [f"file: {self.path}  ({'loaded' if self.exists else 'not found — run: ryoser --init-config'})"]
        rows += [f"ERROR  {e}" for e in self.errors]
        rows += [f"print  {m}" for m in self.messages]
        return rows


def write_template(path: Optional[Path] = None, force: bool = False) -> Path:
    path = Path(path) if path else config_path()
    if path.exists() and not force:
        raise FileExistsError(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULT_TEMPLATE, encoding="utf-8")
    return path
