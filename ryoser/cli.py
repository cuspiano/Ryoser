"""ryoser.cli — command-line entry point."""
from __future__ import annotations

import argparse
import os
import sys

from pathlib import Path

from . import __version__, web
from . import config as cfgmod
from .engine import engine_command


def _clear_cache() -> int:
    count = 0
    if web.CACHE_DIR.is_dir():
        for path in web.CACHE_DIR.iterdir():
            try:
                path.unlink()
                count += 1
            except OSError:
                pass
    print(f"cleared {count} cache files")
    return 0


def _dump(target: str, width: int, focus: bool) -> int:
    try:
        url, _ = web.normalize_input(target)
        doc = web.fetch_document(url)
    except (ValueError, RuntimeError) as exc:
        print(f"ryoser: {exc}", file=sys.stderr)
        return 1
    lines, _ = web.layout(doc.blocks, width, focus)
    print(f"{doc.title}\n{doc.url}\n")
    print("\n".join("".join(seg[0] for seg in line) for line in lines))
    print(f"\n— {doc.source} · ↓{web.fmt_bytes(doc.wire)} on the wire · {len(doc.links)} links", file=sys.stderr)
    return 0


def _save(targets) -> int:
    """Fetch pages now (e.g. while a connection is available) and keep them for offline reading."""
    if not targets:
        print("ryoser: --save needs one or more URLs", file=sys.stderr)
        return 2
    failures = 0
    for target in targets:
        try:
            url, _ = web.normalize_input(target)
            doc = web.fetch_document(url, on_binary=lambda resp, ct: (resp.close(reusable=False), web.Document("", "", [], kind="binary"))[1])
            if doc.kind == "binary":
                raise RuntimeError("not a text page")
            web.cache_pin(url, doc.title)
            if doc.url != url:
                web.cache_pin(doc.url, doc.title)
            note = "  (cut short — raise --budget)" if doc.truncated else ""
            print(f"saved  {web.fmt_bytes(doc.wire):>7}  {doc.title}{note}")
        except (ValueError, RuntimeError) as exc:
            failures += 1
            print(f"failed         {target}: {str(exc).splitlines()[0]}", file=sys.stderr)
    print(f"— {web.fmt_bytes(web.STATS.wire)} on the wire in total", file=sys.stderr)
    return 1 if failures else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="ryoser",
        description="Ryoser — keyboard-first terminal browser. One tab bar, history and downloads folder "
                    "for every engine: the built-in low-data reader, Carbonyl and Browsh.",
        epilog="Examples: ryoser example.com | ryoser '? terminal browsers' | ryoser --engine carbonyl https://example.com")
    ap.add_argument("target", nargs="*", help="URL, host, or search words")
    ap.add_argument("-e", "--engine", "--backend", dest="engine", choices=("reader", "carbonyl", "browsh", "auto"),
                    help="engine for the first tab (default: your saved choice, normally reader)")
    ap.add_argument("--downloads", metavar="DIR", help="downloads folder for this run")
    ap.add_argument("--config", metavar="FILE", help="config file (default ~/.config/ryoser/config.lua)")
    ap.add_argument("--init-config", action="store_true", help="write a documented config.lua template and exit")
    ap.add_argument("--offline", action="store_true", help="never touch the network: read only saved/cached pages")
    ap.add_argument("--budget", type=int, metavar="KB", help="max data per page in KB (default 256)")
    ap.add_argument("--save", action="store_true", help="fetch the given URLs, keep them for offline reading, and exit (no UI)")
    ap.add_argument("--dump", action="store_true", help="print the rendered page as text and exit (reader)")
    ap.add_argument("-w", "--width", type=int, default=80, help="line width for --dump")
    ap.add_argument("--no-focus", action="store_true", help="--dump: keep nav/footer boilerplate")
    ap.add_argument("--clear-cache", action="store_true", help="delete the reader's page cache and exit")
    ap.add_argument("--version", action="version", version=f"ryoser {__version__}")
    args = ap.parse_args(argv)

    if args.config:
        os.environ["RYOSER_CONFIG"] = args.config
    if args.init_config:
        try:
            print(f"wrote {cfgmod.write_template()}")
            return 0
        except FileExistsError as exc:
            print(f"ryoser: {exc} already exists (delete it to regenerate)", file=sys.stderr)
            return 1
    cfg = cfgmod.Config.load()
    web.CONFIG.update(user_agent=cfg.get("user_agent"), accept_language=cfg.get("accept_language"),
                      search_default=cfg.search_default, search_engines=dict(cfg.search_engines),
                      page_cache=bool(cfg.get("page_cache")), reader_css=bool(cfg.get("reader_css")),
                      adblock=bool(cfg.get("adblock")), adblock_domains=list(cfg.adblock_domains),
                      adblock_keywords=list(cfg.adblock_keywords))
    web.CONFIG["cookies"] = cfg.get("cookies")
    if cfg.get("cookies") == "persistent":
        web.cookies_load()
    if cfg.explicit("budget_kb"):
        web.CONFIG["budget"] = cfg.get("budget_kb") * 1024
    if args.offline:
        web.CONFIG["offline"] = True
    if args.budget:
        web.CONFIG["budget"] = max(16, args.budget) * 1024
    if args.clear_cache:
        return _clear_cache()
    if args.save:
        rc = _save(args.target)
        web.cookies_save(force=True)
        return rc
    target = " ".join(args.target)
    if args.dump:
        if not target:
            ap.error("--dump needs a URL")
        return _dump(target, args.width, not args.no_focus)
    if args.downloads:
        os.environ["RYOSER_DOWNLOAD_DIR"] = args.downloads
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Ryoser needs an interactive terminal. Run it directly, or use --dump URL.", file=sys.stderr)
        return 2

    from .shell import Shell
    from .store import Store
    engine = None if args.engine in (None, "auto") else args.engine
    if args.engine == "auto":
        engine = "reader"
    store = Store(web.DATA_DIR)
    shell = Shell(store, target or None, engine, cfg)
    shell.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
