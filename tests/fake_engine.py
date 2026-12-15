#!/usr/bin/env python3
"""A stand-in for Carbonyl/Browsh: full-screen app that addresses the whole terminal absolutely."""
import os, select, signal, sys, termios, tty

out = lambda s: (os.write(1, s.encode()), None)[1]
state = {"redraw": True, "keys": []}
signal.signal(signal.SIGWINCH, lambda *a: state.update(redraw=True))
url = sys.argv[-1] if len(sys.argv) > 1 else "none"


def draw():
    rows, cols = os.get_terminal_size(1)[0], os.get_terminal_size(1)[1]
    out("\x1b[2J\x1b[H")
    out(f"\x1b[1;1H\x1b[38;2;200;30;30mFAKE-ENGINE TOP {rows}x{cols} {url}\x1b[0m")
    out(f"\x1b[{rows};1HFAKE-ENGINE BOTTOM")
    out(f"\x1b[3;1HKEYS:{''.join(state['keys'])[-30:]}")
    out("\x1b]2;Fake Page Title\x07")
    out("\x1b[?1000h\x1b[?1006h\x1b[?25l")
    state["redraw"] = False


tty.setraw(0)
out("\x1b[?1049h")
try:
    while True:
        if state["redraw"]:
            draw()
        r, _, _ = select.select([0], [], [], 0.05)
        if r:
            data = os.read(0, 1024)
            if not data:
                break
            if b"Q" in data:
                break
            state["keys"].append(data.decode("latin1").replace("\x1b", "^").replace("\r", "<CR>"))
            state["redraw"] = True
finally:
    out("\x1b[?1049l")
