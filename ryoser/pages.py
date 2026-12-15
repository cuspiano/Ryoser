"""ryoser.pages — Ryoser's own pages (home, history, bookmarks, downloads, help) as plain documents."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Optional

from .web import A, B, Block, C, D, Document, H, Link, N, Run, _row, cache_pinned, fmt_bytes

BADGE = {"reader": "R", "carbonyl": "C", "browsh": "B"}


def _link_row(label: str, idx: int, prefix: str = "", suffix: str = "", spaced: bool = False, style: int = A) -> Block:
    runs = [Run(prefix, D, None)] if prefix else []
    runs += [Run(label, style, idx), Run(f" [{idx + 1}]", D, idx)]
    if suffix:
        runs.append(Run(suffix, D, None))
    return Block("pre", spaced, 0, "", runs, 0)


def _day_label(ts: int, now: float) -> str:
    day, today = time.localtime(ts), time.localtime(now)
    if day[:3] == today[:3]:
        return "TODAY"
    if day[:3] == time.localtime(now - 86400)[:3]:
        return "YESTERDAY"
    return time.strftime("%a %d %b %Y", day).upper()


def home_page(store, engines: dict, downloads_dir: Path) -> Document:
    rows = [
        _row(H, "力  R Y O K U  /  R Y O S E R"),
        _row(D, "POWER & BEAUTY, IN THE TERMINAL"),
        _row(N, "Text first, as few bytes as possible — built for slow, filtered or intranet-only links.", spaced=True),
        _row(H, "§ START", spaced=True),
        _row(N, "  M-l  address / search        M-t  new tab          M-x  command palette"),
        _row(N, "  M-h  history                 M-d  downloads        M-b  bookmarks"),
        _row(N, "  M-s  save page for offline   M-a  read later       M-o  offline mode      M-v  saved pages"),
        _row(N, "  f    link hints (type letters to open a link / press a button)   Enter on a form field edits it"),
        _row(N, "  M-f  RSS / Atom feed inbox         M-i  ask the AI about this page    M-I  summarize"),
        _row(N, "  M-u  re-open closed tab"),
        _row(N, "  M-x  google · gmail · drive · calendar · reload-config · save-text · view-source"),
        _row(N, "  +    load the rest of a page that was cut short (reader tabs)"),
        _row(N, "  M-e  switch engine — Carbonyl/Browsh are HEAVY: scripts, images, styles. The reader is not."),
        _row(D, "  M- means Alt. If Alt doesn't work in your terminal, press Ctrl+\\ then the key."),
        _row(H, "§ ENGINES", spaced=True),
    ]
    for name, ok in engines.items():
        mark = "●" if ok else "○"
        note = "" if ok else "   not found — see install-carbonyl.sh / README"
        rows.append(Block("pre", False, 0, "", [Run(f"  {mark} {name:<9}", N if ok else D, None),
                                                Run(note, D, None)], 0))
    rows.append(_row(D, f"  downloads → {downloads_dir}", spaced=True))
    rows.append(_row(H, "§ BOOKMARKS", spaced=True))
    links, meta = [], []
    marks = store.bookmarks()[:30]
    for item in marks:
        links.append(Link(item["title"] or item["url"], item["url"]))
        meta.append(item["url"])
        rows.append(_link_row("  " + (item["title"] or item["url"]), len(links) - 1))
    if not marks:
        rows.append(_row(D, "  none yet — press M-m on any page"))
    rows.append(_row(D, "力と美のために  ·  FOR THE SAKE OF POWER AND BEAUTY", spaced=True))
    return Document("Ryoser", "ryoser://home", rows, links, "LOCAL", "text/plain", kind="home", meta=meta)


def history_page(store, query: str = "") -> Document:
    now = time.time()
    entries = store.recent(300, query)
    rows = [_row(H, "§ HISTORY" + (f"   filter: {query}" if query else "")),
            _row(D, "Enter open in new tab · x delete · / filter · C clear all")]
    links, meta = [], []
    last_day = None
    for e in entries:
        day = _day_label(e["last"], now)
        if day != last_day:
            rows.append(_row(H, day, spaced=True))
            last_day = day
        links.append(Link(e["title"] or e["url"], e["url"]))
        meta.append(e["url"])
        stamp = time.strftime("%H:%M", time.localtime(e["last"]))
        badge = BADGE.get(e.get("engine", "reader"), "R")
        rows.append(_link_row(e["title"] or e["url"], len(links) - 1, prefix=f"{stamp} {badge}  ",
                              suffix=f"  ×{e['visits']}" if e["visits"] > 1 else ""))
        if e["title"]:
            rows.append(_row(D, f"           {e['url']}"))
    if not entries:
        rows.append(_row(D, "Nothing here yet." if not query else "No matches.", spaced=True))
    return Document("History", "ryoser://history", rows, links, "LOCAL", "text/plain", kind="history", meta=meta)


def bookmarks_page(store) -> Document:
    rows = [_row(H, "§ BOOKMARKS"), _row(D, "Enter open in new tab · x remove")]
    links, meta = [], []
    for item in store.bookmarks():
        links.append(Link(item["title"] or item["url"], item["url"]))
        meta.append(item["url"])
        rows.append(_link_row(item["title"] or item["url"], len(links) - 1, spaced=len(links) == 1))
        if item["title"]:
            rows.append(_row(D, f"    {item['url']}"))
    if not links:
        rows.append(_row(D, "No bookmarks yet. Press M-m on any page.", spaced=True))
    return Document("Bookmarks", "ryoser://bookmarks", rows, links, "LOCAL", "text/plain", kind="bookmarks", meta=meta)


def _bar(frac: float, width: int = 20) -> str:
    filled = max(0, min(width, int(frac * width)))
    return "█" * filled + "░" * (width - filled)


def downloads_page(store, dm) -> Document:
    directory = store.downloads_dir
    rows = [_row(H, "§ DOWNLOADS"), _row(D, f"→ {directory}"),
            _row(D, "Enter/o open file · c cancel · r retry/resume · x remove entry · X delete file")]
    links, meta = [], []
    known = set()
    now = time.time()
    for d in store.downloads(100):
        known.add(d["name"])
        live = dm.progress(d["id"]) if dm else None
        links.append(Link(d["name"], "file://" + d["path"]))
        meta.append(d["id"])
        idx = len(links) - 1
        status = d["status"]
        icon = {"done": "✓", "active": "↓", "failed": "✗", "cancelled": "·", "interrupted": "…"}.get(status, "?")
        rows.append(_link_row(d["name"], idx, prefix=f"{icon} ", spaced=idx == 0,
                              style=A if status == "done" else (D if status in ("cancelled", "interrupted") else A)))
        if status == "active":
            got = live.got if live else d["got"]
            total = live.total if live else d["total"]
            speed = f"  {fmt_bytes(int(live.speed))}/s" if live and live.speed else ""
            if total:
                rows.append(_row(C, f"    {_bar(got / total)} {int(100 * got / total):3d}%  {fmt_bytes(got)}/{fmt_bytes(total)}{speed}"))
            else:
                rows.append(_row(C, f"    {fmt_bytes(got)} downloaded{speed}"))
        elif status == "done":
            rows.append(_row(D, f"    {fmt_bytes(d['total'])} · {time.strftime('%d %b %H:%M', time.localtime(d['finished'] or d['started']))}"))
        else:
            rows.append(_row(D, f"    {status}" + (f" · {d['error']}" if d["error"] else "") + ("  (r to resume)" if status != "cancelled" else "")))
        rows.append(_row(D, f"    {d['url']}"))
    if not links:
        rows.append(_row(D, "No downloads yet.", spaced=True))
    try:
        extra = sorted(p for p in directory.iterdir() if p.is_file() and not p.name.endswith(".part") and p.name not in known)
    except OSError:
        extra = []
    if extra:
        rows.append(_row(H, "§ ALSO IN THE FOLDER", spaced=True))
        for p in extra[:50]:
            try:
                size = fmt_bytes(p.stat().st_size)
            except OSError:
                size = "?"
            rows.append(_row(D, f"  {p.name}   {size}"))
    return Document("Downloads", "ryoser://downloads", rows, links, "LOCAL", "text/plain", kind="downloads", meta=meta)


def help_page(commands: list) -> Document:
    rows = [_row(H, "§ KEYBOARD GUIDE"),
            _row(D, "M- is Alt. No Alt? press Ctrl+\\ first, then the key.  M-x opens the palette with every command.")]
    rows.append(_row(H, "§ COMMANDS", spaced=True))
    for cmd in commands:
        if cmd.name.startswith(("goto-",)):
            continue
        keys = cmd.keys or ""
        plain = ("  [" + " ".join(cmd.reader) + "]") if cmd.reader else ""
        rows.append(_row(N, f"  {keys:<8} {cmd.name:<20} {cmd.desc}{plain}"))
    rows += [
        _row(H, "§ READER TABS", spaced=True),
        _row(D, "  Plain keys shown in [brackets] above run in reader tabs. 1-9 open a link by number."),
        _row(D, "  Rebind anything in config.lua:  ryoser.bind_reader(\"x\", \"close-tab\")  ·  ryoser.bind(\"M-g\", \"open\")"),
        _row(H, "§ ENGINE TABS (Carbonyl, Browsh)", spaced=True),
        _row(N, "  Every key goes to the engine except the M- / leader chords above."),
        _row(D, "  Ryoser keeps the tab bar, history and downloads; engines draw only the page area."),
    ]
    return Document("Help", "ryoser://help", rows, [], "LOCAL", "text/plain", kind="help")


def saved_page(store, offline: bool) -> Document:
    """Pages kept on this device for offline reading, plus the read-later queue."""
    rows = [_row(H, "§ SAVED FOR OFFLINE"),
            _row(D, f"Network: {'OFFLINE — reading from this device only' if offline else 'online'}   ·   Enter open · x forget · F fetch the queue now")]
    links, meta = [], []
    saved = cache_pinned()
    total = sum(e["size"] for e in saved)
    rows.append(_row(N, f"{len(saved)} saved page(s), {fmt_bytes(total)} on disk (compressed)", spaced=True))
    for e in saved:
        links.append(Link(e["title"] or e["url"], e["url"]))
        meta.append(("saved", e["url"]))
        rows.append(_link_row(e["title"] or e["url"], len(links) - 1, prefix="● ", suffix=f"  {fmt_bytes(e['size'])}"))
        if e["title"]:
            rows.append(_row(D, f"    {e['url']}"))
    queue = store.queue_list()
    rows.append(_row(H, f"§ READ-LATER QUEUE ({sum(1 for q in queue if q['status'] != 'done')} waiting)", spaced=True))
    if not queue:
        rows.append(_row(D, "Empty. Press M-a on a page or Q on a link: it is fetched later, when you have a connection."))
    for q in queue:
        links.append(Link(q["title"] or q["url"], q["url"]))
        meta.append(("queue", q["url"]))
        icon = {"pending": "○", "done": "●", "failed": "✗", "active": "↓"}.get(q["status"], "○")
        note = f"  {q['status']}" + (f" · {q['error']}" if q["error"] else "") + (f" · {fmt_bytes(q['bytes'])}" if q["bytes"] else "")
        rows.append(_link_row(q["title"] or q["url"], len(links) - 1, prefix=f"{icon} ", suffix=note))
    return Document("Saved", "ryoser://saved", rows, links, "LOCAL", "text/plain", kind="saved", meta=meta)



def feed_page(store, unread_only: bool = False) -> Document:
    """Combined RSS/Atom inbox, ordered by the time Ryoser received each entry."""
    feeds = store.feeds()
    items = store.feed_items(300, unread_only=unread_only)
    unread = sum(1 for item in store.feed_items(500) if not item["is_read"])
    rows = [
        _row(H, "§ ARC FEED  /  YOUR WEB, YOUR TIMELINE"),
        _row(D, f"{len(feeds)} source(s) · {unread} unread · {len(items)} item(s) shown"),
        _row(D, "r refresh · a add RSS/Atom · m manage sources · u unread-only · x mark selected read", spaced=True),
    ]
    links, meta = [], []
    if not feeds:
        rows.append(_row(H, "§ NO FEEDS YET", spaced=True))
        rows.append(_row(N, "Add a feed with M-x → feed-add, or open a site that advertises an RSS/Atom feed."))
    elif not items:
        rows.append(_row(H, "§ YOUR FEED IS EMPTY", spaced=True))
        rows.append(_row(D, "Press r to fetch your subscriptions."))
    last_feed = None
    for item in items:
        if item["feed_id"] != last_feed:
            rows.append(_row(H, "§ " + (item["feed_title"] or "UNTITLED FEED")[:64].upper(), spaced=True))
            last_feed = item["feed_id"]
        links.append(Link(item["title"] or item["url"], item["url"]))
        meta.append(int(item["id"]))
        marker = "●" if item["is_read"] else "◆"
        stamp = (item["published"] or "")[:10]
        rows.append(_link_row((item["title"] or "(untitled entry)")[:140], len(links) - 1,
                              prefix=f"{marker} ", suffix=(f"  {stamp}" if stamp else ""),
                              style=D if item["is_read"] else A))
        if item["summary"]:
            rows.append(_row(D, "    " + item["summary"][:220]))
    return Document("Feed", "ryoser://feed", rows, links, "LOCAL", "text/plain", kind="feed", meta=meta)


def feeds_page(store) -> Document:
    rows = [_row(H, "§ FEED SOURCES"),
            _row(D, "Enter opens the source URL · x removes a subscription · a adds a source · r refreshes", spaced=True)]
    links, meta = [], []
    for feed in store.feeds():
        label = f"[{feed.get('space') or 'General'}] {feed['title'] or feed['url']}"
        links.append(Link(label, feed["url"]))
        meta.append(("feed-source", int(feed["id"])))
        rows.append(_link_row(label, len(links) - 1,
                              prefix="◉ ", suffix=("  ! " + feed["last_error"][:56] if feed["last_error"] else "")))
        rows.append(_row(D, "    " + feed["url"]))
        if feed["updated"]:
            rows.append(_row(D, "    last refreshed " + time.strftime("%Y-%m-%d %H:%M", time.localtime(feed["updated"]))))
    if not links:
        rows.append(_row(D, "No subscribed sources. Add one with M-x → feed-add."))
    return Document("Feed sources", "ryoser://feeds", rows, links, "LOCAL", "text/plain", kind="feeds", meta=meta)

def config_page(cfg, commands: list, chords: dict, reader_map: dict) -> Document:
    from .config import OPTIONS
    rows = [_row(H, "§ CONFIG"), _row(D, "Edit the file, then run reload-config (M-x).")]
    for line in cfg.summary():
        rows.append(_row(C if not line.startswith("ERROR") else H, line))
    rows.append(_row(H, "§ OPTIONS (ryoser.opt.*)", spaced=True))
    for key, (kind, default, desc) in OPTIONS.items():
        mark = "●" if cfg.explicit(key) else " "
        rows.append(_row(N if cfg.explicit(key) else D, f"{mark} {key:<18} {str(cfg.get(key))!r:<28} {desc}"))
    rows.append(_row(H, f"§ THEME  preset: {cfg.theme_preset}   overrides: {', '.join(cfg.theme_overrides) or 'none'}", spaced=True))
    custom = [(k, t, r) for k, t, r in cfg.binds]
    rows.append(_row(H, "§ YOUR KEY BINDINGS", spaced=True))
    if not custom:
        rows.append(_row(D, "none — ryoser.bind(\"M-g\", \"open\")   ryoser.bind_reader(\"x\", \"close-tab\")"))
    for key, target, reader in custom:
        rows.append(_row(N, f"  {'reader' if reader else 'global'}  {key:<10} → {target if isinstance(target, str) else '(Lua function)'}"))
    if cfg.search_engines or cfg.search_default:
        rows.append(_row(H, "§ SEARCH", spaced=True))
        if cfg.search_default:
            rows.append(_row(N, f"  default → {cfg.search_default}"))
        for k, v in cfg.search_engines.items():
            rows.append(_row(N, f"  {k:<6} → {v}"))
    ai = cfg.ai
    rows.append(_row(H, "§ AI / GOOGLE", spaced=True))
    rows.append(_row(N, f"  ai:     {ai.get('provider', 'not configured')}" + (f" · {ai.get('model')}" if ai.get("model") else "") + ("  (key set)" if ai.get("api_key") else "")))
    rows.append(_row(N, f"  google: {'client configured' if cfg.google.get('client_id') else 'not configured'}"))
    return Document("Config", "ryoser://config", rows, [], "LOCAL", "text/plain", kind="config")


def ai_page(thread: dict, info: str) -> Document:
    """The conversation with the AI about one page, as a document."""
    import re
    rows = [_row(H, f"§ AI · {thread['page_title'][:70]}"),
            _row(D, info),
            _row(D, "a ask a follow-up · y copy last answer · M-p back to the page", spaced=False)]
    if not thread["page_text"] and not thread.get("need_fetch"):
        rows.append(_row(D, "(no page text — answering as a general question)"))
    for log_index, (kind, text) in enumerate(thread["log"]):
        if kind == "a" and log_index == len(thread["log"]) - 1 and thread.get("streaming"):
            text = text + "▌"
        elif kind == "a" and log_index == len(thread["log"]) - 1 and thread.get("revealing"):
            text = thread.get("reveal_text", "")[:thread.get("reveal_shown", 0)] + "▌"
        if kind == "q":
            rows.append(_row(H, "▌ You", spaced=True))
            rows.append(Block("p", False, 0, "", [Run(text, B, None)], 0))
        elif kind == "e":
            rows.append(_row(H, "▌ Error", spaced=True))
            for line in text.splitlines():
                rows.append(Block("p", False, 0, "", [Run(line, D, None)], 0))
        else:
            rows.append(_row(H, "▌ AI", spaced=True))
            in_code, para = False, []

            def flush():
                if para:
                    rows.append(Block("p", True, 0, "", [Run(" ".join(para), N, None)], 0))
                    para.clear()
            for line in text.splitlines():
                if line.strip().startswith("```"):
                    flush()
                    in_code = not in_code
                elif in_code:
                    rows.append(Block("pre", False, 2, "", [Run(line, C, None)], 0))
                elif not line.strip():
                    flush()
                elif re.match(r"^\s*([-*•]|\d+[.)])\s+", line):
                    flush()
                    m = re.match(r"^\s*([-*•]|\d+[.)])\s+(.*)", line)
                    bullet = "· " if m.group(1) in "-*•" else m.group(1) + " "
                    rows.append(Block("p", False, 0, bullet, [Run(m.group(2), N, None)], 0))
                else:
                    para.append(line.strip().lstrip("#").strip() if line.startswith("#") else line.strip())
            flush()
    if thread["pending"] and thread.get("streaming"):
        rows.append(_row(D, "ARC AI · receiving response…", spaced=True))
    elif thread["pending"]:
        rows.append(_row(D, "ARC AI is reading the page context…", spaced=True))
    elif thread.get("revealing"):
        shown = thread.get("reveal_shown", 0)
        total = len(thread.get("reveal_text", ""))
        rows.append(_row(D, f"ARC AI · composing answer {shown}/{total} characters", spaced=True))
    if thread["bytes"]:
        rows.append(_row(D, f"AI traffic for this page: {fmt_bytes(thread['bytes'])}", spaced=True))
    return Document("AI", "ryoser://ai", rows, [], "AI", "text/plain", kind="ai")
