"""ryoser.downloads — streaming file downloads into the Ryoser downloads directory."""
from __future__ import annotations

import mimetypes
import os
import re
import threading
import time
import zlib
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlparse

from . import web


def sanitize_name(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip(" .")
    if len(name) > 150:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:140] + dot + ext[:9]) if dot and len(ext) <= 9 else name[:150]
    return name or "download"


def pick_name(headers, url: str, ctype: str) -> str:
    cd = headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", cd, re.I)
    if m:
        name = unquote(m.group(1).strip().strip('"'))
    else:
        m = re.search(r'filename\s*=\s*"?([^";]+)"?', cd, re.I)
        name = m.group(1).strip() if m else unquote(urlparse(url).path.rsplit("/", 1)[-1])
    name = sanitize_name(name)
    if "." not in name:
        ext = mimetypes.guess_extension(ctype or "") or ""
        name += ext
    return name


def unique_path(directory: Path, name: str) -> Path:
    path = directory / name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    n = 1
    while path.exists() or Path(str(path) + ".part").exists():
        path = directory / (f"{stem} ({n}).{ext}" if ext else f"{stem} ({n})")
        n += 1
    return path


class Live:
    """In-memory progress for one running download."""
    def __init__(self, dl_id: int, name: str, path: str, total: int):
        self.id, self.name, self.path, self.total = dl_id, name, path, total
        self.got = 0
        self.speed = 0.0
        self.cancel = threading.Event()


class DownloadManager:
    def __init__(self, store, notify: Callable[[], None] = lambda: None):
        self.store = store
        self.notify = notify
        self.live: dict[int, Live] = {}
        self.lock = threading.Lock()

    # ── public API ──
    def active_count(self) -> int:
        with self.lock:
            return len(self.live)

    def progress(self, dl_id: int) -> Optional[Live]:
        with self.lock:
            return self.live.get(dl_id)

    def adopt(self, resp: "web.Response", ctype: str) -> "web.Document":
        """on_binary hook for web.fetch_document: take over an already-open response."""
        name = pick_name(resp.headers, resp.url, ctype)
        threading.Thread(target=self._run_response, args=(resp, resp.url, name, ctype, 0, None), daemon=True).start()
        rows = [web._row(web.H, "§ DOWNLOAD STARTED"), web._row(web.N, name, spaced=True),
                web._row(web.D, f"→ {self.store.downloads_dir}")]
        return web.Document(name, resp.url, rows, [], "DOWNLOAD", ctype, kind="download")

    def start_url(self, url: str, resume_id: Optional[int] = None, headers: Optional[dict] = None,
                  name: Optional[str] = None) -> None:
        threading.Thread(target=self._run_url, args=(url, resume_id, headers, name), daemon=True).start()

    def cancel(self, dl_id: int) -> bool:
        with self.lock:
            live = self.live.get(dl_id)
        if live:
            live.cancel.set()
            return True
        return False

    def retry(self, dl_id: int) -> bool:
        row = self.store.download(dl_id)
        if not row or row["status"] == "active" or row["status"] == "done":
            return False
        self.start_url(row["url"], resume_id=dl_id)
        return True

    # ── workers ──
    def _headers(self, offset: int = 0) -> dict:
        h = {"User-Agent": web.USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity", "DNT": "1"}
        if offset:
            h["Range"] = f"bytes={offset}-"
        return h

    def _run_url(self, url: str, resume_id: Optional[int], extra: Optional[dict] = None, hint: Optional[str] = None) -> None:
        offset, row = 0, None
        if resume_id is not None:
            row = self.store.download(resume_id)
            part = Path(row["path"] + ".part") if row else None
            offset = part.stat().st_size if part and part.exists() else 0
        try:
            resp = web.http_get(web.wire_url(url), {**self._headers(offset), **(extra or {})})
        except Exception as exc:
            if row:
                self.store.update_download(resume_id, status="failed", error=str(exc)[:200])
            else:
                name = sanitize_name(urlparse(url).path.rsplit("/", 1)[-1])
                dl_id = self.store.add_download(url, name, str(self.store.downloads_dir / name))
                self.store.update_download(dl_id, status="failed", error=str(exc)[:200], finished=int(time.time()))
            self.notify()
            return
        ctype = resp.headers.get_content_type()
        if row:
            name = row["name"]
        elif hint and not resp.headers.get("Content-Disposition"):
            name = sanitize_name(hint)
        else:
            name = pick_name(resp.headers, resp.url, ctype)
        self._run_response(resp, url, name, ctype, offset, resume_id)

    def _run_response(self, resp, url: str, name: str, ctype: str, offset: int, resume_id: Optional[int]) -> None:
        store = self.store
        dl_id = resume_id
        try:
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status} {resp.reason}")
            directory = store.downloads_dir
            directory.mkdir(parents=True, exist_ok=True)
            if resume_id is not None and resp.status == 206 and offset:
                path = Path(store.download(resume_id)["path"])
                mode = "ab"
            else:
                offset = 0
                if resume_id is not None:
                    path = Path(store.download(resume_id)["path"])
                else:
                    with self.lock:                      # reserve the name so parallel downloads can't collide
                        path = unique_path(directory, name)
                        Path(str(path) + ".part").touch()
                mode = "wb"
            length = resp.headers.get("Content-Length")
            total = (int(length) + offset) if length and length.isdigit() else 0
            if dl_id is None:
                dl_id = store.add_download(url, path.name, str(path), total)
            store.update_download(dl_id, status="active", total=total, error="", got=offset)
            live = Live(dl_id, path.name, str(path), total)
            live.got = offset
            with self.lock:
                self.live[dl_id] = live
            self.notify()

            enc = (resp.headers.get("Content-Encoding") or "").lower()
            decoder = zlib.decompressobj(32 + zlib.MAX_WBITS) if enc in ("gzip", "x-gzip", "deflate") else None
            part = Path(str(path) + ".part")
            last, last_got, started = time.time(), offset, time.time()
            with open(part, mode) as fh:
                while True:
                    if live.cancel.is_set():
                        raise InterruptedError("cancelled")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    data = decoder.decompress(chunk) if decoder else chunk
                    fh.write(data)
                    live.got += len(data)
                    now = time.time()
                    if now - last >= 0.25:
                        live.speed = (live.got - last_got) / (now - last)
                        store.update_download(dl_id, got=live.got)
                        last, last_got = now, live.got
                        self.notify()
            os.replace(part, path)
            resp.close(reusable=True)
            store.update_download(dl_id, status="done", got=live.got, total=live.got, finished=int(time.time()))
        except InterruptedError:
            resp.close(reusable=False)
            if dl_id is not None:
                try:
                    os.remove(str(path) + ".part")
                except OSError:
                    pass
                store.update_download(dl_id, status="cancelled", finished=int(time.time()))
        except Exception as exc:
            resp.close(reusable=False)
            if dl_id is None:
                dl_id = store.add_download(url, name, str(store.downloads_dir / name))
            store.update_download(dl_id, status="failed", error=str(exc)[:200], finished=int(time.time()))
        finally:
            with self.lock:
                self.live.pop(dl_id, None) if dl_id is not None else None
            self.notify()
