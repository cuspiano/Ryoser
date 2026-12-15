"""ryoser.luacfg — a small, sandboxed Lua interpreter for configuration files.

Pure Python, no dependencies. Supported: nil/boolean/number/string, tables, local/global variables,
functions and closures, if/elseif/else, while, numeric and generic (pairs/ipairs) for, do, return,
break, all arithmetic / comparison / logical operators, `..` and `#`, method calls (`s:upper()`),
and a safe subset of the standard library (string, table, math, os.getenv/time/date).

Deliberately missing: io, require, load, debug, metatables, goto, coroutines, os.execute.
A step limit stops runaway scripts.
"""
from __future__ import annotations

import math
import os
import re
import time
from typing import Any, Optional

MAX_STEPS = 2_000_000


class LuaError(Exception):
    pass


class LuaTable:
    __slots__ = ("d",)

    def __init__(self, d: Optional[dict] = None):
        self.d = d if d is not None else {}

    @staticmethod
    def key(k):
        if isinstance(k, bool):
            return ("bool", k)
        if isinstance(k, float) and k.is_integer():
            return int(k)
        return k

    def get(self, k):
        return self.d.get(self.key(k))

    def set(self, k, v) -> None:
        k = self.key(k)
        if k is None:
            raise LuaError("table index is nil")
        if v is None:
            self.d.pop(k, None)
        else:
            self.d[k] = v

    def length(self) -> int:
        n = 0
        while (n + 1) in self.d:
            n += 1
        return n

    def pairs(self) -> list:
        ints = [(k, self.d[k]) for k in sorted(k for k in self.d if isinstance(k, int) and not isinstance(k, bool))]
        rest = [(k[1] if isinstance(k, tuple) else k, v) for k, v in self.d.items()
                if not (isinstance(k, int) and not isinstance(k, bool))]
        return ints + rest

    def to_py(self):
        """Dict (or list, if it is a pure sequence) with nested tables converted. Functions stay as-is."""
        n = self.length()
        if n and n == len(self.d):
            return [v.to_py() if isinstance(v, LuaTable) else v for v in (self.d[i] for i in range(1, n + 1))]
        return {k: (v.to_py() if isinstance(v, LuaTable) else v) for k, v in self.pairs()}


class Multi(list):
    """Multiple return values."""


class LuaFunction:
    def __init__(self, params, vararg, body, scope, interp, name="?"):
        self.params, self.vararg, self.body, self.scope, self.interp, self.name = params, vararg, body, scope, interp, name

    def __call__(self, *args):
        res = self.interp.call(self, list(args), 0)
        return res[0] if res else None


class _Return(Exception):
    def __init__(self, values):
        self.values = values


class _Break(Exception):
    pass


class _Iter:
    def __init__(self, items):
        self.items = items


# ───────────────────────────── lexer ─────────────────────────────

KEYWORDS = {"and", "break", "do", "else", "elseif", "end", "false", "for", "function", "if", "in", "local",
            "nil", "not", "or", "repeat", "return", "then", "true", "until", "while"}
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NUM_RE = re.compile(r"0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
LONG_RE = re.compile(r"\[(=*)\[")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
OPS3 = {"..."}
OPS2 = {"==", "~=", "<=", ">=", "..", "//"}


def tokenize(src: str, chunk: str) -> list:
    out, i, n, line = [], 0, len(src), 1

    def err(msg):
        raise LuaError(f"{chunk}:{line}: {msg}")

    while i < n:
        c = src[i]
        if c == "\n":
            line += 1; i += 1; continue
        if c in " \t\r":
            i += 1; continue
        if src.startswith("--", i):
            i += 2
            m = LONG_RE.match(src, i)
            if m:
                close = "]" + m.group(1) + "]"
                j = src.find(close, m.end())
                if j < 0:
                    err("unfinished long comment")
                line += src.count("\n", i, j)
                i = j + len(close)
            else:
                j = src.find("\n", i)
                i = n if j < 0 else j
            continue
        if c.isalpha() or c == "_":
            m = NAME_RE.match(src, i)
            word = m.group()
            out.append(("kw" if word in KEYWORDS else "name", word, line))
            i = m.end(); continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            m = NUM_RE.match(src, i)
            text = m.group()
            val = int(text, 16) if text[:2].lower() == "0x" else (float(text) if re.search(r"[.eE]", text) else int(text))
            out.append(("num", val, line))
            i = m.end(); continue
        if c in "\"'":
            q, i, buf = c, i + 1, []
            while True:
                if i >= n or src[i] == "\n":
                    err("unfinished string")
                ch = src[i]
                if ch == q:
                    i += 1; break
                if ch == "\\":
                    i += 1
                    e = src[i] if i < n else ""
                    if e == "x":
                        buf.append(chr(int(src[i + 1:i + 3], 16))); i += 3
                    elif e.isdigit():
                        m = re.match(r"\d{1,3}", src[i:]); buf.append(chr(int(m.group()))); i += len(m.group())
                    elif e == "z":
                        i += 1
                        while i < n and src[i] in " \t\r\n":
                            line += src[i] == "\n"; i += 1
                    elif e == "\n":
                        buf.append("\n"); line += 1; i += 1
                    elif e == "u" and src[i + 1:i + 2] == "{":
                        j = src.index("}", i); buf.append(chr(int(src[i + 2:j], 16))); i = j + 1
                    elif e in ESCAPES:
                        buf.append(ESCAPES[e]); i += 1
                    else:
                        err(f"invalid escape sequence '\\{e}'")
                else:
                    buf.append(ch); i += 1
            out.append(("str", "".join(buf), line)); continue
        if c == "[":
            m = LONG_RE.match(src, i)
            if m:
                close = "]" + m.group(1) + "]"
                j = src.find(close, m.end())
                if j < 0:
                    err("unfinished long string")
                text = src[m.end():j]
                if text.startswith("\n"):
                    text = text[1:]
                out.append(("str", text, line))
                line += src.count("\n", i, j)
                i = j + len(close); continue
        three, two = src[i:i + 3], src[i:i + 2]
        if three in OPS3:
            out.append(("op", three, line)); i += 3
        elif two in OPS2:
            out.append(("op", two, line)); i += 2
        elif c in "+-*/%^#<>=(){}[];:,.":
            out.append(("op", c, line)); i += 1
        else:
            err(f"unexpected symbol '{c}'")
    out.append(("eof", None, line))
    return out


# ───────────────────────────── parser ─────────────────────────────

class Parser:
    def __init__(self, tokens: list, chunk: str):
        self.t, self.p, self.chunk = tokens, 0, chunk

    def err(self, msg: str):
        raise LuaError(f"{self.chunk}:{self.t[self.p][2]}: {msg}")

    def peek(self):
        return self.t[self.p]

    def nxt(self):
        tok = self.t[self.p]
        self.p += 1
        return tok

    def check(self, kind, val=None) -> bool:
        tok = self.t[self.p]
        return tok[0] == kind and (val is None or tok[1] == val)

    def accept(self, kind, val=None):
        if self.check(kind, val):
            return self.nxt()
        return None

    def expect(self, kind, val=None):
        if not self.check(kind, val):
            got = self.t[self.p]
            self.err(f"'{val or kind}' expected near '{got[1] if got[0] != 'eof' else '<eof>'}'")
        return self.nxt()

    def block(self) -> list:
        stmts = []
        while True:
            tok = self.peek()
            if tok[0] == "eof" or (tok[0] == "kw" and tok[1] in ("end", "else", "elseif", "until")):
                return stmts
            if tok[0] == "kw" and tok[1] == "return":
                self.nxt()
                exprs = []
                if not (self.check("eof") or self.check("kw", "end") or self.check("kw", "else")
                        or self.check("kw", "elseif") or self.check("op", ";")):
                    exprs = self.exprlist()
                self.accept("op", ";")
                stmts.append(("return", exprs, tok[2]))
                return stmts
            stmt = self.statement()
            if stmt:
                stmts.append(stmt)

    def statement(self):
        tok = self.peek()
        line = tok[2]
        if self.accept("op", ";"):
            return None
        if tok[0] == "kw":
            k = tok[1]
            if k == "if":
                self.nxt()
                clauses = []
                cond = self.expr(); self.expect("kw", "then")
                clauses.append((cond, self.block()))
                other = None
                while True:
                    if self.accept("kw", "elseif"):
                        cond = self.expr(); self.expect("kw", "then")
                        clauses.append((cond, self.block()))
                    elif self.accept("kw", "else"):
                        other = self.block(); self.expect("kw", "end"); break
                    else:
                        self.expect("kw", "end"); break
                return ("if", clauses, other, line)
            if k == "while":
                self.nxt(); cond = self.expr(); self.expect("kw", "do")
                body = self.block(); self.expect("kw", "end")
                return ("while", cond, body, line)
            if k == "do":
                self.nxt(); body = self.block(); self.expect("kw", "end")
                return ("do", body, line)
            if k == "for":
                self.nxt()
                first = self.expect("name")[1]
                if self.accept("op", "="):
                    start = self.expr(); self.expect("op", ",")
                    stop = self.expr()
                    step = self.expr() if self.accept("op", ",") else ("num", 1)
                    self.expect("kw", "do"); body = self.block(); self.expect("kw", "end")
                    return ("fornum", first, start, stop, step, body, line)
                names = [first]
                while self.accept("op", ","):
                    names.append(self.expect("name")[1])
                self.expect("kw", "in")
                exprs = self.exprlist()
                self.expect("kw", "do"); body = self.block(); self.expect("kw", "end")
                return ("forin", names, exprs, body, line)
            if k == "break":
                self.nxt(); return ("break", line)
            if k == "function":
                self.nxt()
                name = self.expect("name")[1]
                target = ("name", name, line)
                is_method = False
                fname = name
                while self.check("op", ".") or self.check("op", ":"):
                    sep = self.nxt()[1]
                    key = self.expect("name")[1]
                    fname += sep + key
                    target = ("index", target, ("str", key), line)
                    if sep == ":":
                        is_method = True
                        break
                func = self.funcbody(fname, is_method)
                return ("assign", [target], [func], line)
            if k == "local":
                self.nxt()
                if self.accept("kw", "function"):
                    name = self.expect("name")[1]
                    return ("localfunc", name, self.funcbody(name, False), line)
                names = [self.expect("name")[1]]
                while self.accept("op", ","):
                    names.append(self.expect("name")[1])
                exprs = self.exprlist() if self.accept("op", "=") else []
                return ("local", names, exprs, line)
            if k == "repeat":
                self.err("'repeat' is not supported in Ryoser config files")
        expr = self.suffixed()
        if self.check("op", "=") or self.check("op", ","):
            targets = [expr]
            while self.accept("op", ","):
                targets.append(self.suffixed())
            self.expect("op", "=")
            exprs = self.exprlist()
            for t in targets:
                if t[0] not in ("name", "index"):
                    self.err("cannot assign to this expression")
            return ("assign", targets, exprs, line)
        if expr[0] not in ("call", "method"):
            self.err("syntax error (expression is not a statement)")
        return ("callstat", expr, line)

    def funcbody(self, name: str, is_method: bool):
        self.expect("op", "(")
        params = ["self"] if is_method else []
        vararg = False
        if not self.check("op", ")"):
            while True:
                if self.accept("op", "..."):
                    vararg = True; break
                params.append(self.expect("name")[1])
                if not self.accept("op", ","):
                    break
        self.expect("op", ")")
        body = self.block()
        self.expect("kw", "end")
        return ("func", params, vararg, body, name)

    def exprlist(self) -> list:
        exprs = [self.expr()]
        while self.accept("op", ","):
            exprs.append(self.expr())
        return exprs

    BINPRI = {"or": (1, 1), "and": (2, 2), "<": (3, 3), ">": (3, 3), "<=": (3, 3), ">=": (3, 3), "~=": (3, 3),
              "==": (3, 3), "..": (5, 4), "+": (6, 6), "-": (6, 6), "*": (7, 7), "/": (7, 7), "//": (7, 7),
              "%": (7, 7), "^": (10, 9)}
    UNARY_PRI = 8

    def expr(self, limit: int = 0):
        tok = self.peek()
        if (tok[0] == "kw" and tok[1] == "not") or (tok[0] == "op" and tok[1] in ("-", "#")):
            self.nxt()
            left = ("un", tok[1], self.expr(self.UNARY_PRI), tok[2])
        else:
            left = self.simple()
        while True:
            tok = self.peek()
            op = tok[1] if tok[0] in ("op", "kw") else None
            if op not in self.BINPRI:
                break
            lp, rp = self.BINPRI[op]
            if lp <= limit:
                break
            self.nxt()
            right = self.expr(rp)
            left = ("and", left, right) if op == "and" else ("or", left, right) if op == "or" else ("bin", op, left, right, tok[2])
        return left

    def simple(self):
        tok = self.peek()
        k, v, line = tok
        if k == "num":
            self.nxt(); return ("num", v)
        if k == "str":
            self.nxt(); return ("str", v)
        if k == "kw" and v in ("nil", "true", "false"):
            self.nxt(); return (v,)
        if k == "kw" and v == "function":
            self.nxt(); return self.funcbody("anonymous", False)
        if k == "op" and v == "...":
            self.nxt(); return ("vararg",)
        if k == "op" and v == "{":
            return self.table()
        return self.suffixed()

    def primary(self):
        tok = self.peek()
        if tok[0] == "name":
            self.nxt(); return ("name", tok[1], tok[2])
        if tok[0] == "op" and tok[1] == "(":
            self.nxt(); e = self.expr(); self.expect("op", ")")
            return ("paren", e)
        self.err(f"unexpected symbol near '{tok[1] if tok[0] != 'eof' else '<eof>'}'")

    def suffixed(self):
        e = self.primary()
        while True:
            tok = self.peek()
            line = tok[2]
            if tok[0] == "op" and tok[1] == ".":
                self.nxt(); e = ("index", e, ("str", self.expect("name")[1]), line)
            elif tok[0] == "op" and tok[1] == "[":
                self.nxt(); k = self.expr(); self.expect("op", "]"); e = ("index", e, k, line)
            elif tok[0] == "op" and tok[1] == ":":
                self.nxt(); name = self.expect("name")[1]
                e = ("method", e, name, self.callargs(), line)
            elif (tok[0] == "op" and tok[1] in ("(", "{")) or tok[0] == "str":
                e = ("call", e, self.callargs(), line)
            else:
                return e

    def callargs(self) -> list:
        tok = self.peek()
        if tok[0] == "str":
            self.nxt(); return [("str", tok[1])]
        if tok[0] == "op" and tok[1] == "{":
            return [self.table()]
        self.expect("op", "(")
        args = [] if self.check("op", ")") else self.exprlist()
        self.expect("op", ")")
        return args

    def table(self):
        self.expect("op", "{")
        items = []
        while not self.check("op", "}"):
            if self.check("op", "["):
                self.nxt(); k = self.expr(); self.expect("op", "]"); self.expect("op", "=")
                items.append(("kv", k, self.expr()))
            elif self.check("name") and self.t[self.p + 1][:2] == ("op", "="):
                name = self.nxt()[1]; self.nxt()
                items.append(("kv", ("str", name), self.expr()))
            else:
                items.append(("pos", self.expr()))
            if not (self.accept("op", ",") or self.accept("op", ";")):
                break
        self.expect("op", "}")
        return ("table", items)


# ───────────────────────────── interpreter ─────────────────────────────

class Scope:
    __slots__ = ("vars", "parent")

    def __init__(self, parent=None):
        self.vars, self.parent = {}, parent

    def find(self, name):
        s = self
        while s is not None:
            if name in s.vars:
                return s
            s = s.parent
        return None


def tostr(v) -> str:
    if v is None:
        return "nil"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return f"{v:.1f}"
        return repr(v)
    if isinstance(v, LuaTable):
        return f"table: 0x{id(v) & 0xffffff:06x}"
    if isinstance(v, (LuaFunction,)) or callable(v):
        return f"function: 0x{id(v) & 0xffffff:06x}"
    return str(v)


def type_name(v) -> str:
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, LuaTable):
        return "table"
    return "function"


def tonum(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            s = v.strip()
            return int(s, 16) if s[:2].lower() == "0x" else (int(s) if re.fullmatch(r"[+-]?\d+", s) else float(s))
        except ValueError:
            return None
    return None


class Interpreter:
    def __init__(self, chunk: str = "config"):
        self.chunk = chunk
        self.steps = 0
        self.globals = Scope()
        self.printed: list = []
        self._install_stdlib()

    # ── public ──
    def run(self, src: str, chunk: Optional[str] = None):
        chunk = chunk or self.chunk
        self.chunk = chunk
        tree = Parser(tokenize(src, chunk), chunk).block()
        scope = Scope(self.globals)
        try:
            self.exec_block(tree, scope)
        except _Return as r:
            return r.values[0] if r.values else None
        except _Break:
            raise LuaError(f"{chunk}: break outside a loop")
        return None

    def set_global(self, name: str, value) -> None:
        self.globals.vars[name] = value

    def get_global(self, name: str):
        return self.globals.vars.get(name)

    def call(self, fn, args: list, line: int) -> list:
        self.tick(line)
        if isinstance(fn, LuaFunction):
            scope = Scope(fn.scope)
            for i, p in enumerate(fn.params):
                scope.vars[p] = args[i] if i < len(args) else None
            if fn.vararg:
                scope.vars["..."] = args[len(fn.params):]
            try:
                self.exec_block(fn.body, scope)
            except _Return as r:
                return r.values
            return []
        if callable(fn):
            try:
                res = fn(*args)
            except LuaError:
                raise
            except _Return:
                raise
            except Exception as exc:
                raise LuaError(f"{self.chunk}:{line}: error in host function: {exc}") from exc
            if isinstance(res, Multi):
                return list(res)
            return [res] if res is not None else []
        raise LuaError(f"{self.chunk}:{line}: attempt to call a {type_name(fn)} value")

    def tick(self, line=0) -> None:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise LuaError(f"{self.chunk}:{line}: script ran too long (step limit)")

    # ── statements ──
    def exec_block(self, stmts: list, scope: Scope) -> None:
        for st in stmts:
            self.exec_stmt(st, scope)

    def exec_stmt(self, st, scope: Scope) -> None:
        kind, line = st[0], st[-1] if isinstance(st[-1], int) else 0
        self.tick(line)
        if kind == "local":
            vals = self.eval_list(st[2], scope)
            for i, name in enumerate(st[1]):
                scope.vars[name] = vals[i] if i < len(vals) else None
        elif kind == "assign":
            vals = self.eval_list(st[2], scope)
            for i, target in enumerate(st[1]):
                self.assign(target, vals[i] if i < len(vals) else None, scope)
        elif kind == "callstat":
            self.eval_multi(st[1], scope)
        elif kind == "if":
            for cond, body in st[1]:
                if self.truthy(self.eval(cond, scope)):
                    self.exec_block(body, Scope(scope))
                    return
            if st[2] is not None:
                self.exec_block(st[2], Scope(scope))
        elif kind == "while":
            try:
                while self.truthy(self.eval(st[1], scope)):
                    self.tick(line)
                    self.exec_block(st[2], Scope(scope))
            except _Break:
                pass
        elif kind == "do":
            self.exec_block(st[1], Scope(scope))
        elif kind == "fornum":
            start, stop, step = (self.eval(e, scope) for e in st[2:5])
            start, stop, step = tonum(start), tonum(stop), tonum(step)
            if None in (start, stop, step) or step == 0:
                raise LuaError(f"{self.chunk}:{line}: 'for' limits must be numbers (step not zero)")
            i = start
            try:
                while (i <= stop) if step > 0 else (i >= stop):
                    inner = Scope(scope)
                    inner.vars[st[1]] = i
                    self.tick(line)
                    self.exec_block(st[5], inner)
                    i += step
            except _Break:
                pass
        elif kind == "forin":
            vals = self.eval_list(st[2], scope)
            it = vals[0] if vals else None
            if not isinstance(it, _Iter):
                raise LuaError(f"{self.chunk}:{line}: only pairs()/ipairs() iterators are supported in 'for ... in'")
            try:
                for item in it.items:
                    inner = Scope(scope)
                    for i, name in enumerate(st[1]):
                        inner.vars[name] = item[i] if i < len(item) else None
                    self.tick(line)
                    self.exec_block(st[3], inner)
            except _Break:
                pass
        elif kind == "break":
            raise _Break()
        elif kind == "return":
            raise _Return(self.eval_list(st[1], scope))
        elif kind == "localfunc":
            scope.vars[st[1]] = None
            scope.vars[st[1]] = self.make_function(st[2], scope)

    def assign(self, target, value, scope: Scope) -> None:
        if target[0] == "name":
            owner = scope.find(target[1])
            (owner or self.globals).vars[target[1]] = value
        else:
            obj = self.eval(target[1], scope)
            key = self.eval(target[2], scope)
            if not isinstance(obj, LuaTable):
                raise LuaError(f"{self.chunk}:{target[3]}: attempt to index a {type_name(obj)} value")
            obj.set(key, value)

    # ── expressions ──
    @staticmethod
    def truthy(v) -> bool:
        return v is not None and v is not False

    def make_function(self, node, scope: Scope) -> LuaFunction:
        return LuaFunction(node[1], node[2], node[3], scope, self, node[4])

    def eval_list(self, exprs: list, scope: Scope) -> list:
        out: list = []
        for i, e in enumerate(exprs):
            if i == len(exprs) - 1 and e[0] in ("call", "method", "vararg"):
                out.extend(self.eval_multi(e, scope))
            else:
                out.append(self.eval(e, scope))
        return out

    def eval_multi(self, e, scope: Scope) -> list:
        k = e[0]
        if k == "call":
            fn = self.eval(e[1], scope)
            return self.call(fn, self.eval_list(e[2], scope), e[3])
        if k == "method":
            obj = self.eval(e[1], scope)
            fn = self.index(obj, e[2], e[4])
            return self.call(fn, [obj] + self.eval_list(e[3], scope), e[4])
        if k == "vararg":
            return list(scope_lookup(scope, "...") or [])
        return [self.eval(e, scope)]

    def index(self, obj, key, line: int):
        if isinstance(obj, LuaTable):
            return obj.get(key)
        if isinstance(obj, str):
            lib = self.globals.vars.get("string")
            return lib.get(key) if lib else None
        raise LuaError(f"{self.chunk}:{line}: attempt to index a {type_name(obj)} value")

    def eval(self, e, scope: Scope):
        k = e[0]
        if k == "num" or k == "str":
            return e[1]
        if k == "name":
            owner = scope.find(e[1])
            return owner.vars[e[1]] if owner else self.globals.vars.get(e[1])
        if k == "nil":
            return None
        if k == "true":
            return True
        if k == "false":
            return False
        if k == "index":
            return self.index(self.eval(e[1], scope), self.eval(e[2], scope), e[3])
        if k in ("call", "method"):
            res = self.eval_multi(e, scope)
            return res[0] if res else None
        if k == "paren":
            return self.eval(e[1], scope)
        if k == "func":
            return self.make_function(e, scope)
        if k == "table":
            t = LuaTable()
            pos = 1
            for i, item in enumerate(e[1]):
                if item[0] == "kv":
                    t.set(self.eval(item[1], scope), self.eval(item[2], scope))
                elif i == len(e[1]) - 1 and item[1][0] in ("call", "method", "vararg"):
                    for v in self.eval_multi(item[1], scope):
                        t.set(pos, v); pos += 1
                else:
                    t.set(pos, self.eval(item[1], scope)); pos += 1
            return t
        if k == "and":
            left = self.eval(e[1], scope)
            return self.eval(e[2], scope) if self.truthy(left) else left
        if k == "or":
            left = self.eval(e[1], scope)
            return left if self.truthy(left) else self.eval(e[2], scope)
        if k == "un":
            v = self.eval(e[2], scope)
            op, line = e[1], e[3]
            if op == "not":
                return not self.truthy(v)
            if op == "#":
                if isinstance(v, str):
                    return len(v)
                if isinstance(v, LuaTable):
                    return v.length()
                raise LuaError(f"{self.chunk}:{line}: attempt to get length of a {type_name(v)} value")
            n = tonum(v)
            if n is None:
                raise LuaError(f"{self.chunk}:{line}: attempt to perform arithmetic on a {type_name(v)} value")
            return -n
        if k == "bin":
            return self.binop(e[1], self.eval(e[2], scope), self.eval(e[3], scope), e[4])
        if k == "vararg":
            args = scope_lookup(scope, "...") or []
            return args[0] if args else None
        raise LuaError(f"{self.chunk}: cannot evaluate {k}")

    def binop(self, op: str, a, b, line: int):
        def bad(what="perform arithmetic on"):
            culprit = b if tonum(a) is not None else a
            raise LuaError(f"{self.chunk}:{line}: attempt to {what} a {type_name(culprit)} value")
        if op == "..":
            if isinstance(a, (str, int, float)) and not isinstance(a, bool) and isinstance(b, (str, int, float)) and not isinstance(b, bool):
                return tostr(a) + tostr(b)
            bad("concatenate")
        if op == "==":
            return a == b and type_name(a) == type_name(b)
        if op == "~=":
            return not (a == b and type_name(a) == type_name(b))
        if op in ("<", ">", "<=", ">="):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) or isinstance(a, str) and isinstance(b, str):
                return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
            raise LuaError(f"{self.chunk}:{line}: attempt to compare {type_name(a)} with {type_name(b)}")
        x, y = tonum(a), tonum(b)
        if x is None or y is None:
            bad()
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "/":
            if y == 0:
                return math.inf if x > 0 else (-math.inf if x < 0 else math.nan)
            return x / y
        if op == "//":
            if y == 0:
                raise LuaError(f"{self.chunk}:{line}: attempt to perform 'n//0'")
            return x // y
        if op == "%":
            if y == 0:
                raise LuaError(f"{self.chunk}:{line}: attempt to perform 'n%%0'")
            return x % y
        if op == "^":
            return float(x) ** y
        raise LuaError(f"{self.chunk}:{line}: unknown operator {op}")

    # ── stdlib ──
    def _install_stdlib(self) -> None:
        G = self.globals.vars
        interp = self

        def lua_print(*a):
            interp.printed.append("\t".join(tostr(x) for x in a))

        def lua_error(msg=None, *_):
            raise LuaError(tostr(msg))

        def lua_assert(v=None, msg="assertion failed!", *_):
            if not Interpreter.truthy(v):
                raise LuaError(tostr(msg))
            return v

        def lua_pcall(fn=None, *args):
            try:
                return Multi([True] + interp.call(fn, list(args), 0))
            except LuaError as exc:
                return Multi([False, str(exc)])

        def lua_pairs(t=None):
            if not isinstance(t, LuaTable):
                raise LuaError("bad argument #1 to 'pairs' (table expected)")
            return _Iter([(k, v) for k, v in t.pairs()])

        def lua_ipairs(t=None):
            if not isinstance(t, LuaTable):
                raise LuaError("bad argument #1 to 'ipairs' (table expected)")
            return _Iter([(i, t.d[i]) for i in range(1, t.length() + 1)])

        def lua_tonumber(v=None, base=None):
            if base is not None and isinstance(v, str):
                try:
                    return int(v.strip(), int(base))
                except ValueError:
                    return None
            return tonum(v)

        def lua_select(n=None, *rest):
            if n == "#":
                return len(rest)
            return Multi(list(rest[int(n) - 1:]))

        G.update({"print": lua_print, "error": lua_error, "assert": lua_assert, "pcall": lua_pcall,
                  "pairs": lua_pairs, "ipairs": lua_ipairs, "tostring": tostr, "tonumber": lua_tonumber,
                  "type": type_name, "select": lua_select})

        def s_sub(s, i=1, j=-1):
            s = tostr(s); n = len(s)
            i, j = int(i), int(j)
            i = max(1, n + i + 1 if i < 0 else i)
            j = n + j + 1 if j < 0 else min(j, n)
            return s[i - 1:j] if i <= j else ""

        def s_format(fmt, *args):
            out, it = [], iter(args)
            for m in re.finditer(r"%(?:%|[-+ #0]*\d*(?:\.\d+)?[diouxXeEfgGcsq])|[^%]+", fmt):
                tok = m.group()
                if tok == "%%":
                    out.append("%")
                elif tok.startswith("%"):
                    conv, v = tok[-1], next(it, None)
                    if conv == "s":
                        out.append(tok % tostr(v))
                    elif conv == "q":
                        out.append('"' + tostr(v).replace("\\", "\\\\").replace('"', '\\"') + '"')
                    elif conv == "c":
                        out.append(chr(int(v)))
                    elif conv in "di":
                        out.append(tok.replace(conv, "d") % int(tonum(v)))
                    else:
                        out.append(tok % tonum(v))
                else:
                    out.append(tok)
            return "".join(out)

        string = LuaTable({
            "upper": lambda s, *_: tostr(s).upper(), "lower": lambda s, *_: tostr(s).lower(),
            "len": lambda s, *_: len(tostr(s)), "sub": s_sub, "format": s_format,
            "rep": lambda s, n, sep="": tostr(sep).join([tostr(s)] * max(0, int(n))),
            "reverse": lambda s, *_: tostr(s)[::-1],
            "find": lambda s, pat, init=1, plain=None: _find(tostr(s), tostr(pat), int(init)),
            "gsub": lambda s, pat, rep, *_: Multi(_gsub(tostr(s), tostr(pat), tostr(rep))),
        })

        def _find(s, pat, init):
            i = s.find(pat, max(0, init - 1))
            return Multi([i + 1, i + len(pat)]) if i >= 0 else None

        def _gsub(s, pat, rep):          # plain-text replacement only (no Lua patterns)
            return [s.replace(pat, rep), s.count(pat)]

        G["string"] = string

        def t_insert(t, a, b=None):
            if b is None:
                t.set(t.length() + 1, a)
            else:
                n = t.length()
                for i in range(n, int(a) - 1, -1):
                    t.set(i + 1, t.get(i))
                t.set(a, b)

        def t_remove(t, pos=None):
            n = t.length()
            if n == 0:
                return None
            pos = n if pos is None else int(pos)
            v = t.get(pos)
            for i in range(pos, n):
                t.set(i, t.get(i + 1))
            t.set(n, None)
            return v

        def t_sort(t, cmp=None):
            items = [t.get(i) for i in range(1, t.length() + 1)]
            if cmp is None:
                items.sort()
            else:
                import functools
                items.sort(key=functools.cmp_to_key(
                    lambda x, y: -1 if Interpreter.truthy((interp.call(cmp, [x, y], 0) or [None])[0]) else
                    (1 if Interpreter.truthy((interp.call(cmp, [y, x], 0) or [None])[0]) else 0)))
            for i, v in enumerate(items, 1):
                t.set(i, v)

        G["table"] = LuaTable({
            "insert": t_insert, "remove": t_remove, "sort": t_sort,
            "concat": lambda t, sep="", *_: tostr(sep).join(tostr(t.get(i)) for i in range(1, t.length() + 1)),
            "unpack": lambda t, *_: Multi([t.get(i) for i in range(1, t.length() + 1)]),
        })
        G["math"] = LuaTable({
            "floor": lambda x: math.floor(tonum(x)), "ceil": lambda x: math.ceil(tonum(x)),
            "max": lambda *a: max(tonum(x) for x in a), "min": lambda *a: min(tonum(x) for x in a),
            "abs": lambda x: abs(tonum(x)), "sqrt": lambda x: math.sqrt(tonum(x)),
            "huge": math.inf, "pi": math.pi,
            "fmod": lambda a, b: math.fmod(tonum(a), tonum(b)),
        })
        G["os"] = LuaTable({
            "getenv": lambda name=None, *_: os.environ.get(tostr(name)),
            "time": lambda *_: int(time.time()),
            "date": lambda fmt="%c", *_: time.strftime(tostr(fmt).lstrip("!")),
            "clock": lambda *_: time.process_time(),
        })


def scope_lookup(scope: Scope, name: str):
    owner = scope.find(name)
    return owner.vars[name] if owner else None
