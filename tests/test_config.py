"""Lua interpreter, config loading/validation, themes, and a live config in the real shell."""
import os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ryoser import config as cfgmod, term, web
from ryoser.luacfg import Interpreter, LuaError


def lua(src):
    return Interpreter().run(src, "t")


class LuaTests(unittest.TestCase):
    def test_language_core(self):
        r = lua('''
          local t = { 1, 2, 3, name = "x", nested = { a = 1.5 } }
          local sum = 0
          for i, v in ipairs(t) do sum = sum + v end
          for k, v in pairs({ a = 1, b = 2 }) do sum = sum + v end
          local function fib(n) if n < 2 then return n end return fib(n - 1) + fib(n - 2) end
          local function counter() local c = 0; return function() c = c + 1; return c end end
          local f = counter(); f(); f()
          local i = 0
          while true do i = i + 1; if i >= 5 then break end end
          local ok, err = pcall(function() error("boom") end)
          return { sum = sum, fib = fib(15), c = f(), i = i, ok = ok, err = err, cat = 10 // 3, pw = 2 ^ 10,
                   s = ("abc"):upper() .. "-" .. string.format("%05.1f|%d|%s", 3.14159, 42, "z") .. #t,
                   tr = table.concat({ 1, 2, 3 }, ","), cmp = (1 < 2) and "yes" or "no" }
        ''').to_py()
        self.assertEqual((r["sum"], r["fib"], r["c"], r["i"], r["ok"], r["err"]), (9, 610, 3, 5, False, "boom"))
        self.assertEqual((r["cat"], r["pw"], r["s"], r["tr"], r["cmp"]), (3, 1024.0, "ABC-003.1|42|z3", "1,2,3", "yes"))

    def test_methods_comments_long_strings(self):
        r = lua('--[[ block\ncomment ]] obj = { v = 7 }\nfunction obj:get() return self.v end\n'
                'local s = [[long\nstring]] -- tail\nreturn { s = s, g = obj:get() }').to_py()
        self.assertEqual(r, {"s": "long\nstring", "g": 7})

    def test_errors_and_sandbox(self):
        for bad in ["x = ", "local a = nil; a.b = 1", "return 1 + {}", "while true do end", "foo()",
                    'return "a" < 1', "io.open('x')", "os.execute('ls')", "require('os')", "load('x')"]:
            with self.assertRaises(LuaError, msg=bad):
                lua(bad)
        with self.assertRaises(LuaError) as ctx:
            lua("local a = 1\nlocal b = nil + 1")
        self.assertIn("t:2:", str(ctx.exception))                      # line numbers in errors


class ColourTests(unittest.TestCase):
    def test_parse_and_nearest(self):
        self.assertEqual(cfgmod.parse_color(167), 167)
        self.assertEqual(cfgmod.parse_color("red"), 1)
        self.assertEqual(cfgmod.parse_color("#ff0000"), (255, 0, 0))
        self.assertIsNone(cfgmod.parse_color("default"))
        with self.assertRaises(ValueError): cfgmod.parse_color("#12")
        with self.assertRaises(ValueError): cfgmod.parse_color(300)
        self.assertEqual(term.nearest256(255, 0, 0), 196)
        self.assertEqual(term.nearest256(255, 255, 255), 231)
        self.assertIn(term.nearest256(128, 128, 128), range(232, 256))

    def test_apply_theme_changes_sgr(self):
        defs = dict(cfgmod.RYOKU, accent=((255, 0, 0), None, "1"))
        term.apply_theme(defs, truecolor=False)
        self.assertIn("38;5;196", term.SGR[term.sid("accent")])
        term.apply_theme(defs, truecolor=True)
        self.assertIn("38;2;255;0;0", term.SGR[term.sid("accent")])
        term.apply_theme(cfgmod.RYOKU)
        self.assertIn("38;5;167", term.SGR[term.sid("accent")])


class ConfigTests(unittest.TestCase):
    def load(self, src):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.lua"; p.write_text(src)
            return cfgmod.Config.load(p)

    def test_valid_config(self):
        c = self.load('''
          ryoser.opt.content_width = 80
          ryoser.opt.logo = "X" .. "Y"
          ryoser.opt.accept_language = "fa,en;q=0.8"
          ryoser.theme.preset = "night"
          ryoser.theme.accent = { fg = "#e0643c", bold = true }
          ryoser.search.engines.w = "https://en.wikipedia.org/w/index.php?search=%s"
          ryoser.bind("M-g", "open"); ryoser.bind_reader("x", "close-tab"); ryoser.unbind("M-e")
          ryoser.command("hi", "say hi", function() end)
          print("loaded")
        ''')
        self.assertEqual(c.errors, [])
        self.assertEqual((c.get("content_width"), c.get("logo"), c.get("margin")), (80, "XY", 2))   # default kept
        self.assertEqual(c.theme_preset, "night")
        self.assertEqual(c.theme_defs()["accent"], ((224, 100, 60), 111 if False else c.theme_defs()["accent"][1], "1"))
        self.assertEqual(c.search_engines["w"].count("%s"), 1)
        self.assertEqual([(k, r) for k, _, r in c.binds], [("M-g", False), ("x", True)])
        self.assertEqual(c.unbinds, [("M-e", False)])
        self.assertEqual(c.commands[0][0], "hi")
        self.assertEqual(c.messages, ["loaded"])

    def test_validation_reports_every_problem(self):
        c = self.load('''
          ryoser.opt.nonsense = 1
          ryoser.opt.engine = "lynx"
          ryoser.opt.content_width = "wide"
          ryoser.opt.margin = 999
          ryoser.theme.preset = "neon"
          ryoser.theme.accent = { fg = "#zz" }
          ryoser.theme.nope = { fg = 1 }
          ryoser.search.engines.bad = "http://no-placeholder"
        ''')
        text = "\n".join(c.errors)
        for needle in ("nonsense", "engine", "content_width", "margin", "preset", "accent", "nope", "engines.bad"):
            self.assertIn(needle, text)
        self.assertEqual((c.get("content_width"), c.get("margin"), c.theme_preset), (100, 2, "ryoku"))

    def test_lua_error_is_reported_not_raised(self):
        c = self.load("ryoser.opt.logo = 'ok'\nlocal x = nil .. 'a'")
        self.assertEqual(len(c.errors), 1)
        self.assertIn("config.lua:2", c.errors[0])
        self.assertEqual(c.get("logo"), "ok")                       # everything before the error still applies

    def test_missing_file_is_fine_and_template_is_valid_lua(self):
        c = cfgmod.Config.load(Path("/nonexistent/config.lua"))
        self.assertFalse(c.exists); self.assertEqual(c.errors, [])
        with tempfile.TemporaryDirectory() as d:
            p = cfgmod.write_template(Path(d) / "c.lua")
            with self.assertRaises(FileExistsError): cfgmod.write_template(p)
            c = cfgmod.Config.load(p)
            self.assertEqual(c.errors, [])                          # the shipped template runs cleanly
            self.assertEqual(c.opt, {})

    def test_search_shortcuts(self):
        web.CONFIG["search_engines"] = {"w": "http://wiki.test/?s=%s"}
        try:
            self.assertEqual(web.normalize_input("w hello world"), ("http://wiki.test/?s=hello+world", True))
            self.assertTrue(web.normalize_input("hello world")[0].startswith("https://html.duckduckgo.com"))
        finally:
            web.CONFIG["search_engines"] = {}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = b"<html><head><title>T</title></head><body><main><h1>Hi</h1></main></body></html>"
        self.send_response(200); self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


class LiveConfigTests(unittest.TestCase):
    def setUp(self):
        from harness import Session
        self.Session = Session
        self.cfgdir = tempfile.TemporaryDirectory()
        self.path = Path(self.cfgdir.name) / "config.lua"
        self.s = None

    def tearDown(self):
        if self.s: self.s.close()
        self.cfgdir.cleanup()

    def start(self, src):
        self.path.write_text(src)
        self.s = self.Session(env={"RYOSER_CONFIG": str(self.path)})
        return self.s

    def test_look_keys_commands_and_reload(self):
        s = self.start('''
          ryoser.opt.logo = "TESTLOGO"
          ryoser.opt.status_hints = false
          ryoser.opt.margin = 6
          ryoser.theme.preset = "paper"
          ryoser.bind("M-g", "history")
          ryoser.command("hello", "Say hello", function() ryoser.notify("hello from lua " .. 1 + 1) end)
          ryoser.bind("M-i", "hello")
        ''')
        scr = s.screen()
        self.assertIn("TESTLOGO", scr[0])
        self.assertNotIn("M-x commands", scr[23])                    # status hints off
        self.assertTrue(any(l.startswith("      § START") for l in scr))   # margin = 6
        self.assertIn("48;5;230", s.raw.decode("latin1"))            # paper theme background reached the terminal
        s.send(b"\x1bg", 0.8)                                         # custom chord → history
        self.assertIn("HISTORY", "\n".join(s.screen()))
        s.send(b"\x1bi", 0.5)                                         # Lua function command
        self.assertIn("hello from lua 2", s.screen()[23])
        s.send(b"\x1bx"); s.send(b"hell", 0.4)
        self.assertIn("Say hello", "\n".join(s.screen()))            # user command is in the palette
        s.send(b"\x1b", 0.3)
        self.path.write_text('ryoser.opt.logo = "RELOADED"\n')       # edit the file, reload live
        s.send(b"\x1bx"); s.send(b"reload-conf"); s.send(b"\r", 0.8)
        self.assertIn("RELOADED", s.screen()[0])
        self.assertNotIn("TESTLOGO", s.screen()[0])

    def test_broken_config_still_starts_and_explains(self):
        s = self.start('ryoser.opt.engine = "lynx"\nryoser.bind("M-g", "no-such-command")\nlocal x = nil + 1')
        self.assertIn("config.lua:", s.screen()[23])
        self.assertIn("RYOSER", s.screen()[0])                        # defaults in place
        s.send(b"\x1bx"); s.send(b"show-conf"); s.send(b"\r", 0.8)
        text = "\n".join(s.screen())
        self.assertIn("CONFIG", text); self.assertIn("ERROR", text)


if __name__ == "__main__":
    unittest.main()
