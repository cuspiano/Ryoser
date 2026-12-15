"""ryoser.term — raw terminal, key parsing, theme and a diffing cell screen. Stdlib only."""
from __future__ import annotations

import os
import re
import sys
import termios
import tty
from typing import Optional

from .web import display_width

ESC = "\x1b"

# ───────────────────────────── theme ─────────────────────────────
from .config import RYOKU

STYLE_NAMES = list(RYOKU)
STYLE_ID = {name: i for i, name in enumerate(STYLE_NAMES)}
SGR = [""] * len(STYLE_NAMES)
S_TEXT = STYLE_ID["text"]
_CUBE = (0, 95, 135, 175, 215, 255)


def nearest256(r: int, g: int, b: int) -> int:
    """Closest xterm-256 index to an RGB colour (6x6x6 cube or the grey ramp)."""
    def near(v):
        return min(range(6), key=lambda i: abs(_CUBE[i] - v))
    ri, gi, bi = near(r), near(g), near(b)
    cube = (16 + 36 * ri + 6 * gi + bi, (_CUBE[ri], _CUBE[gi], _CUBE[bi]))
    gl = max(0, min(23, round((((r + g + b) / 3) - 8) / 10)))
    grey = (232 + gl, (8 + 10 * gl,) * 3)
    dist = lambda c: (c[1][0] - r) ** 2 + (c[1][1] - g) ** 2 + (c[1][2] - b) ** 2
    return (cube if dist(cube) <= dist(grey) else grey)[0]


def _color_part(c, base: int, truecolor: bool):
    if c is None:
        return None
    if isinstance(c, tuple):
        return f"{base};2;{c[0]};{c[1]};{c[2]}" if truecolor else f"{base};5;{nearest256(*c)}"
    return f"{base};5;{c}"


def apply_theme(defs: dict, truecolor: bool = False) -> None:
    """(Re)build the SGR table from {style: (fg, bg, flags)}. Missing styles fall back to the default theme."""
    for name, i in STYLE_ID.items():
        fg, bg, flags = defs.get(name, RYOKU[name])
        parts = ["0"] + ([flags] if flags else [])
        for piece in (_color_part(fg, 38, truecolor), _color_part(bg, 48, truecolor)):
            if piece:
                parts.append(piece)
        SGR[i] = f"{ESC}[{';'.join(parts)}m"


apply_theme(RYOKU)


def sid(name: str) -> int:
    return STYLE_ID[name]


# ───────────────────────────── output ─────────────────────────────

def write(data) -> None:
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    view = memoryview(data)
    while view:
        try:
            n = os.write(1, view)
        except BlockingIOError:
            continue
        view = view[n:]


class RawTerminal:
    """Raw mode + alternate screen; always restores the terminal, even after a crash."""

    def __enter__(self):
        self.fd = sys.stdin.fileno()
        self.old = termios.tcgetattr(self.fd)
        tty.setraw(self.fd)
        write(f"{ESC}[?1049h{ESC}[?2004h{ESC}[?25l{ESC}[2J")
        return self

    def __exit__(self, *exc):
        write(f"{ESC}[0m{ESC}[?6l{ESC}[r{ESC}[?1000l{ESC}[?1002l{ESC}[?1003l{ESC}[?1006l"
              f"{ESC}[?2004l{ESC}[?25h{ESC}[?1049l")
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old)
        return False


def terminal_size() -> tuple[int, int]:
    try:
        size = os.get_terminal_size(1)
        return size.lines, size.columns
    except OSError:
        return 24, 80


# ───────────────────────────── screen ─────────────────────────────

class Screen:
    """A cell grid that emits only the rows that changed. Rows in `owned` belong to an engine."""

    def __init__(self) -> None:
        self.rows = self.cols = 0
        self.frame: list = []
        self.shown: list = []
        self.owned: set = set()

    def resize(self, rows: int, cols: int) -> None:
        self.rows, self.cols = rows, cols
        self.frame = [[(" ", S_TEXT)] * cols for _ in range(rows)]
        self.shown = [None] * rows

    def begin(self) -> None:
        blank = (" ", S_TEXT)
        for y in range(self.rows):
            if y not in self.owned:
                self.frame[y] = [blank] * self.cols

    def invalidate(self, rows=None) -> None:
        for y in (range(self.rows) if rows is None else rows):
            if 0 <= y < self.rows:
                self.shown[y] = None

    def fill(self, y: int, style: int, x0: int = 0, x1: Optional[int] = None) -> None:
        if 0 <= y < self.rows:
            x1 = self.cols if x1 is None else min(x1, self.cols)
            row = self.frame[y]
            for x in range(max(0, x0), x1):
                row[x] = (" ", style)

    def put(self, y: int, x: int, text: str, style: int, max_width: Optional[int] = None) -> int:
        """Write text; returns the column after it. Clips at the right edge or max_width."""
        if not 0 <= y < self.rows:
            return x
        limit = self.cols if max_width is None else min(self.cols, x + max_width)
        row = self.frame[y]
        for ch in text:
            w = 1 if ch.isascii() else display_width(ch)
            if w == 0:
                if x > 0 and row[x - 1][0]:
                    row[x - 1] = (row[x - 1][0] + ch, row[x - 1][1])
                continue
            if x < 0:
                x += w
                continue
            if x + w > limit:
                break
            row[x] = (ch, style)
            if w == 2:
                row[x + 1] = ("", style)
            x += w
        return x

    def render(self, wrap: bool = False) -> str:
        out = []
        for y in range(self.rows):
            if y in self.owned:
                continue
            row = self.frame[y]
            key = tuple(row)
            if key == self.shown[y]:
                continue
            self.shown[y] = key
            out.append(f"{ESC}[{y + 1};1H")
            cur, buf = -1, []
            for ch, st in row:
                if st != cur:
                    if buf:
                        out.append("".join(buf))
                        buf = []
                    out.append(SGR[st])
                    cur = st
                buf.append(ch)
            out.append("".join(buf))
        if not out:
            return ""
        body = "".join(out) + f"{ESC}[0m"
        if wrap:                                   # paint chrome without disturbing an engine's cursor/modes
            body = f"{ESC}7{ESC}[?6l{body}{ESC}[?6h{ESC}8"
        return f"{ESC}[?2026h{body}{ESC}[?2026l"


# ───────────────────────────── keys ─────────────────────────────

class Key:
    __slots__ = ("name", "raw", "text", "mouse")

    def __init__(self, name: str, raw: bytes, text: str = "", mouse=None):
        self.name, self.raw, self.text, self.mouse = name, raw, text, mouse

    def __repr__(self) -> str:
        return f"Key({self.name!r})"


CSI_RE = re.compile(rb"\x1b\[([0-?]*)([ -/]*)([@-~])")
TILDE = {1: "Home", 2: "Ins", 3: "Del", 4: "End", 5: "PgUp", 6: "PgDn", 7: "Home", 8: "End",
         11: "F1", 12: "F2", 13: "F3", 14: "F4", 15: "F5", 17: "F6", 18: "F7", 19: "F8", 20: "F9",
         21: "F10", 23: "F11", 24: "F12"}
LETTER = {"A": "Up", "B": "Down", "C": "Right", "D": "Left", "H": "Home", "F": "End", "Z": "BTab",
          "P": "F1", "Q": "F2", "R": "F3", "S": "F4"}


def _utf8_len(lead: int) -> int:
    return 1 if lead < 0x80 else 2 if lead >> 5 == 0b110 else 3 if lead >> 4 == 0b1110 else 4 if lead >> 3 == 0b11110 else 1


class KeyParser:
    def __init__(self) -> None:
        self.buf = b""

    def feed(self, data: bytes) -> list:
        self.buf += data
        b, n, i, keys = self.buf, len(self.buf), 0, []
        while i < n:
            c = b[i]
            if c == 0x1b:
                if i + 1 >= n:
                    keys.append(Key("Esc", b"\x1b"))
                    i += 1
                    continue
                nxt = b[i + 1]
                if nxt == 0x5b:                               # CSI
                    m = CSI_RE.match(b, i)
                    if not m:
                        if n - i < 40 and not re.search(rb"[@-~]", b[i + 2:]):
                            break                              # incomplete: wait for more bytes
                        keys.append(Key("Esc", b"\x1b"))
                        i += 1
                        continue
                    params, _, final = m.group(1), m.group(2), m.group(3)
                    raw = b[i:m.end()]
                    if final == b"~" and params == b"200":     # bracketed paste
                        end = b.find(b"\x1b[201~", m.end())
                        if end < 0:
                            if n - i < (1 << 20):
                                break
                            end = n
                        text = b[m.end():end].decode("utf-8", "replace")
                        raw = b[i:min(n, end + 6)]
                        keys.append(Key("Paste", raw, text))
                        i = min(n, end + 6)
                        continue
                    keys.append(self._csi(params.decode("ascii", "ignore"), final.decode(), raw))
                    i = m.end()
                elif nxt == 0x4f:                              # SS3
                    if i + 2 >= n:
                        break
                    keys.append(Key(LETTER.get(chr(b[i + 2]), "?"), b[i:i + 3]))
                    i += 3
                elif nxt == 0x1b:
                    keys.append(Key("Esc", b"\x1b"))
                    i += 1
                else:                                          # Alt+key
                    ln = _utf8_len(nxt)
                    if i + 1 + ln > n:
                        break
                    ch = b[i + 1:i + 1 + ln].decode("utf-8", "replace")
                    inner = self._ctrl(nxt) if nxt < 0x20 or nxt == 0x7f else ch
                    keys.append(Key("M-" + inner, b[i:i + 1 + ln]))
                    i += 1 + ln
            elif c < 0x20 or c == 0x7f:
                keys.append(Key(self._ctrl(c), bytes([c])))
                i += 1
            else:
                ln = _utf8_len(c)
                if i + ln > n:
                    break
                keys.append(Key(b[i:i + ln].decode("utf-8", "replace"), b[i:i + ln]))
                i += ln
        self.buf = b[i:]
        return keys

    @staticmethod
    def _ctrl(c: int) -> str:
        if c in (10, 13):
            return "Enter"
        if c == 9:
            return "Tab"
        if c in (8, 127):
            return "Backspace"
        if c == 27:
            return "Esc"
        if c == 0:
            return "C-Space"
        if 1 <= c <= 26:
            return "C-" + chr(96 + c)
        return "C-" + {28: "\\", 29: "]", 30: "^", 31: "_"}.get(c, "?")

    @staticmethod
    def _csi(params: str, final: str, raw: bytes) -> Key:
        if params.startswith("<") and final in "Mm":                # SGR mouse
            try:
                btn, x, y = (int(p) for p in params[1:].split(";"))
                return Key("Mouse", raw, mouse=(btn, x, y, final == "M"))
            except ValueError:
                return Key("?", raw)
        if final == "R" or final == "c" or params.startswith("?") or params.startswith(">"):
            return Key("Reply", raw)
        nums = [int(p) if p.isdigit() else 0 for p in params.split(";")] if params else []
        mod = (nums[1] - 1) if len(nums) > 1 and nums[1] > 0 else 0
        if final == "~":
            name = TILDE.get(nums[0] if nums else 0, "?")
        else:
            name = LETTER.get(final, "?")
        prefix = ("C-" if mod & 4 else "") + ("M-" if mod & 2 else "") + ("S-" if mod & 1 and name not in ("BTab",) else "")
        return Key(prefix + name, raw)
