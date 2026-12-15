"""ryoser.engine — host a terminal browser (Carbonyl, Browsh, …) inside a region of Ryoser's screen.

The child runs on its own pty, sized to the page region. Its output is passed straight through,
with three guarantees enforced by `Translator`:

* DECSTBM + DECOM (origin mode) pin the child's absolute cursor addressing to the region, so it can
  neither draw over nor scroll the chrome;
* sequences that would escape the region (alt-screen, full reset, window ops, margin changes, clear
  screen) are rewritten or swallowed;
* titles (OSC 0/2) and requested terminal modes (mouse, cursor, paste) are captured per tab, so
  switching tabs can restore them.
"""
from __future__ import annotations

import errno
import fcntl
import os
import re
import shlex
import shutil
import signal
import struct
import termios
import time
import warnings
from typing import Optional

warnings.filterwarnings("ignore", category=DeprecationWarning, message=".*fork.*")

ESC = b"\x1b"
CSI_RE = re.compile(rb"\x1b\[([0-?]*)([ -/]*)([@-~])")
MOUSE_MODES = {9, 1000, 1001, 1002, 1003, 1005, 1006, 1015, 1016}
SWALLOW_MODES = {47, 1047, 1048, 1049, 6, 2004}

ENGINE_BINARIES = {"carbonyl": "carbonyl", "browsh": "browsh"}
ENGINE_ENV = {"carbonyl": "RYOSER_CARBONYL", "browsh": "RYOSER_BROWSH"}


class Translator:
    def __init__(self, top: int, rows: int):
        self.top, self.rows = top, rows            # top: 1-based screen row of the region's first row
        self.pending = b""
        self.title = ""
        self.mouse: set[int] = set()
        self.cursor_visible = True
        self.child_paste = False
        self.chrome_dirty = False                  # child erased partially (ED 0/1): chrome needs repainting
        self.modes_changed = False
        self.title_changed = False

    def set_region(self, top: int, rows: int) -> None:
        self.top, self.rows = top, rows

    def region_seq(self) -> bytes:
        return f"\x1b[{self.top};{self.top + self.rows - 1}r\x1b[?6h".encode()

    def clear_seq(self) -> bytes:
        return f"\x1b[{self.rows}S".encode()       # scroll the whole region up: blank, cursor untouched

    def activate_seq(self) -> bytes:
        return self.region_seq() + self.clear_seq() + (b"\x1b[?25h" if self.cursor_visible else b"\x1b[?25l")

    def wants_mouse(self) -> bool:
        return bool(self.mouse & {9, 1000, 1002, 1003}) and 1006 in self.mouse

    # ── main entry ──
    def feed(self, data: bytes) -> bytes:
        data = self.pending + data
        self.pending = b""
        out = bytearray()
        i, n = 0, len(data)
        while i < n:
            j = data.find(ESC, i)
            if j < 0:
                out += data[i:]
                break
            out += data[i:j]
            i = j
            if i + 1 >= n:
                self.pending = data[i:]
                break
            c = data[i + 1]
            if c == 0x5B:                                       # CSI
                m = CSI_RE.match(data, i)
                if not m:
                    if n - i < 64 and not re.search(rb"[@-~]", data[i + 2:]):
                        self.pending = data[i:]
                        break
                    out += ESC
                    i += 1
                    continue
                out += self._csi(m.group(1), m.group(2), m.group(3), m.group(0))
                i = m.end()
            elif c in b"]PX^_":                                 # OSC / DCS / SOS / PM / APC
                bel = data.find(b"\x07", i + 2) if c == 0x5D else -1
                st = data.find(b"\x1b\\", i + 2)
                ends = [(e, ln) for e, ln in ((bel, 1), (st, 2)) if e >= 0]
                if not ends:
                    if n - i < 8192:
                        self.pending = data[i:]
                        break
                    out += data[i:]
                    break
                e, ln = min(ends)
                seq = data[i:e + ln]
                if not (c == 0x5D and self._osc(data[i + 2:e])):
                    out += seq
                i = e + ln
            elif c == 0x63:                                     # RIS: don't let it reset the whole terminal
                out += self.region_seq() + self.clear_seq()
                i += 2
            elif 0x20 <= c <= 0x2F:                             # ESC <intermediate> <final>, e.g. charset select
                if i + 2 >= n:
                    self.pending = data[i:]
                    break
                out += data[i:i + 3]
                i += 3
            else:
                out += data[i:i + 2]
                i += 2
        return bytes(out)

    def _osc(self, body: bytes) -> bool:
        """Returns True if the sequence was consumed."""
        ps, _, pt = body.partition(b";")
        if ps in (b"0", b"2"):
            title = pt.decode("utf-8", "replace")
            if title != self.title:
                self.title, self.title_changed = title, True
            return True
        return ps == b"1"

    def _csi(self, params: bytes, inter: bytes, final: bytes, raw: bytes) -> bytes:
        private = params[:1] in (b"?", b"<", b">", b"=")
        f = final
        if f == b"r" and not private and not inter:             # DECSTBM: keep the child's margins inside the region
            nums = [int(p) if p.isdigit() else 0 for p in params.split(b";")] if params else []
            t = nums[0] if nums and nums[0] else 1
            b = nums[1] if len(nums) > 1 and nums[1] else self.rows
            t, b = max(1, min(t, self.rows)), max(1, min(b, self.rows))
            if t >= b:
                t, b = 1, self.rows
            return f"\x1b[{self.top - 1 + t};{self.top - 1 + b}r\x1b[?6h".encode()
        if f in (b"h", b"l") and params.startswith(b"?") and not inter:
            keep = []
            for p in params[1:].split(b";"):
                if not p.isdigit():
                    keep.append(p)
                    continue
                m, on = int(p), f == b"h"
                if m in MOUSE_MODES:
                    (self.mouse.add if on else self.mouse.discard)(m)
                    self.modes_changed = True
                elif m == 2004:
                    self.child_paste = on
                elif m in SWALLOW_MODES:
                    pass
                elif m == 25:
                    self.cursor_visible = on
                    keep.append(p)
                else:
                    keep.append(p)
            extra = b""
            if f == b"h" and (b"1049" in params.split(b";") or b"1047" in params.split(b";")):
                extra = self.clear_seq()                         # entering an alt screen: start blank
            return (b"\x1b[?" + b";".join(keep) + f + b"" if keep else b"") + extra
        if f == b"J" and not private and not inter:
            if params in (b"2", b"3"):
                return self.clear_seq()
            self.chrome_dirty = True                             # ED 0/1 can reach past the region
            return raw
        if f == b"p" and inter == b"!":                          # DECSTR soft reset
            return self.region_seq()
        if f == b"t" and not private and not inter:              # xterm window manipulation
            return b""
        return raw


class EngineProc:
    """A child terminal browser on a pty."""

    def __init__(self, kind: str, argv: list, top: int, rows: int, cols: int, env: Optional[dict] = None):
        self.kind, self.argv = kind, argv
        self.rows, self.cols = rows, cols
        self.tr = Translator(top, rows)
        self.exit_code: Optional[int] = None
        self.redraw_at: Optional[float] = None
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        full_env = dict(os.environ if env is None else env)
        full_env.update(TERM=full_env.get("TERM", "xterm-256color"), LINES=str(rows), COLUMNS=str(cols))
        full_env.setdefault("COLORTERM", "truecolor")
        pid = os.fork()
        if pid == 0:                                             # child: only syscalls until exec
            try:
                os.setsid()
                fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
                for fd in (0, 1, 2):
                    os.dup2(slave, fd)
                if slave > 2:
                    os.close(slave)
                os.close(master)
                os.execvpe(argv[0], argv, full_env)
            except BaseException:
                pass
            os._exit(127)
        os.close(slave)
        self.pid, self.fd = pid, master

    def read(self) -> Optional[bytes]:
        try:
            data = os.read(self.fd, 65536)
        except OSError as exc:
            if exc.errno in (errno.EIO, errno.EBADF):
                data = b""
            elif exc.errno in (errno.EAGAIN, errno.EINTR):
                return b""
            else:
                raise
        if not data:
            self._reap()
            return None
        return data

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.fd, view)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EINTR):
                    time.sleep(0.001)
                    continue
                return
            view = view[n:]

    def resize(self, top: int, rows: int, cols: int) -> None:
        self.rows, self.cols = rows, cols
        self.tr.set_region(top, rows)
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            os.kill(self.pid, signal.SIGWINCH)
        except OSError:
            pass

    def request_redraw(self, top: int, delay: float = 0.06) -> None:
        """Make the child repaint: wiggle the size (rows-1 → rows). Completed by finish_redraw()."""
        if self.rows > 2:
            self.resize(top, self.rows - 1, self.cols)
            self.redraw_at = time.time() + delay

    def finish_redraw(self, top: int, rows: int, cols: int) -> None:
        self.redraw_at = None
        self.resize(top, rows, cols)

    def _reap(self) -> None:
        if self.exit_code is None:
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
                if pid:
                    self.exit_code = os.waitstatus_to_exitcode(status)
            except ChildProcessError:
                self.exit_code = 0

    @property
    def alive(self) -> bool:
        self._reap()
        return self.exit_code is None

    def close(self) -> None:
        if self.exit_code is None:
            for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGKILL):
                try:
                    os.kill(self.pid, sig)
                except OSError:
                    break
                time.sleep(0.05)
                self._reap()
                if self.exit_code is not None:
                    break
        try:
            os.close(self.fd)
        except OSError:
            pass


def engine_command(kind: str, url: str, extra_args: Optional[list] = None) -> Optional[list]:
    """argv for an engine, or None if its binary can't be found. RYOSER_<ENGINE> overrides the command."""
    override = os.environ.get(ENGINE_ENV.get(kind, ""))
    base = shlex.split(override) if override else ([ENGINE_BINARIES[kind]] if kind in ENGINE_BINARIES else [])
    if not base or not shutil.which(base[0]):
        return None
    args = list(extra_args or [])
    if kind == "browsh":
        return base + args + ["--startup-url", url]
    return base + args + [url]
