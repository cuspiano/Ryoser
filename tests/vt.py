"""A tiny xterm-semantics emulator for tests: enough to check that engine output stays in its region."""
import re

CSI = re.compile(r"\x1b\[([0-?]*)([ -/]*)([@-~])")


class VT:
    def __init__(self, rows, cols):
        self.rows, self.cols = rows, cols
        self.grid = [[" "] * cols for _ in range(rows)]
        self.r = self.c = 0
        self.top, self.bot = 0, rows - 1
        self.decom = False
        self.saved = (0, 0, False)
        self.pending_wrap = False
        self.modes = set()

    # helpers
    def _origin(self):
        return self.top if self.decom else 0

    def _clamp_row(self, r):
        lo, hi = (self.top, self.bot) if self.decom else (0, self.rows - 1)
        return max(lo, min(hi, r))

    def _scroll_up(self, n=1):
        for _ in range(n):
            del self.grid[self.top]
            self.grid.insert(self.bot, [" "] * self.cols)

    def _scroll_down(self, n=1):
        for _ in range(n):
            del self.grid[self.bot]
            self.grid.insert(self.top, [" "] * self.cols)

    def _lf(self):
        if self.r == self.bot:
            self._scroll_up()
        elif self.r < self.rows - 1:
            self.r += 1

    def _put(self, ch):
        if self.pending_wrap:
            self.c = 0
            self._lf()
            self.pending_wrap = False
        self.grid[self.r][self.c] = ch
        if self.c == self.cols - 1:
            self.pending_wrap = True
        else:
            self.c += 1

    def feed(self, text):
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == "\x1b":
                m = CSI.match(text, i)
                if m:
                    self._csi(m.group(1), m.group(2), m.group(3))
                    i = m.end()
                    continue
                if i + 1 < n and text[i + 1] == "]":
                    ends = [e for e in (text.find("\x07", i), text.find("\x1b\\", i)) if e >= 0]
                    i = (min(ends) + 1) if ends else n
                    if i < n and text[i - 1] == "\x1b":
                        i += 1
                    continue
                if i + 1 < n and text[i + 1] == "7":
                    self.saved = (self.r, self.c, self.decom); i += 2; continue
                if i + 1 < n and text[i + 1] == "8":
                    self.r, self.c, self.decom = self.saved; self.pending_wrap = False; i += 2; continue
                if i + 1 < n and text[i + 1] == "c":
                    raise AssertionError("RIS reached the terminal")
                i += 2
                continue
            if ch == "\r":
                self.c, self.pending_wrap = 0, False
            elif ch == "\n":
                self._lf()
            elif ch == "\b":
                self.c = max(0, self.c - 1); self.pending_wrap = False
            elif ch >= " ":
                self._put(ch)
            i += 1

    def _csi(self, params, inter, final):
        private = params[:1] in "?<>="
        nums = [int(p) if p.isdigit() else 0 for p in params.lstrip("?<>=").split(";")] if params.lstrip("?<>=") else []
        a = lambda k, d=1: (nums[k] if len(nums) > k and nums[k] else d)
        self.pending_wrap = False
        if final in "Hf" and not private:
            row, col = a(0) - 1, a(1) - 1
            self.r = self._clamp_row(self._origin() + row)
            self.c = max(0, min(self.cols - 1, col))
        elif final == "d":
            self.r = self._clamp_row(self._origin() + a(0) - 1)
        elif final == "G":
            self.c = max(0, min(self.cols - 1, a(0) - 1))
        elif final == "A":
            self.r = self._clamp_row(self.r - a(0))
        elif final == "B":
            self.r = self._clamp_row(self.r + a(0))
        elif final == "C":
            self.c = min(self.cols - 1, self.c + a(0))
        elif final == "D":
            self.c = max(0, self.c - a(0))
        elif final == "J" and not private:
            mode = nums[0] if nums else 0
            if mode == 0:
                for c in range(self.c, self.cols): self.grid[self.r][c] = " "
                for r in range(self.r + 1, self.rows): self.grid[r] = [" "] * self.cols
            elif mode == 1:
                for r in range(0, self.r): self.grid[r] = [" "] * self.cols
                for c in range(0, self.c + 1): self.grid[self.r][c] = " "
            else:
                self.grid = [[" "] * self.cols for _ in range(self.rows)]       # ED ignores margins
        elif final == "K" and not private:
            mode = nums[0] if nums else 0
            rng = range(self.c, self.cols) if mode == 0 else range(0, self.c + 1) if mode == 1 else range(self.cols)
            for c in rng: self.grid[self.r][c] = " "
        elif final == "r" and not private:
            t, b = a(0) - 1, (nums[1] if len(nums) > 1 and nums[1] else self.rows) - 1
            if t < b:
                self.top, self.bot = t, b
                self.r, self.c = (self.top if self.decom else 0), 0
        elif final == "S" and not private:
            self._scroll_up(a(0))
        elif final == "T" and not private:
            self._scroll_down(a(0))
        elif final in "hl" and private:
            on = final == "h"
            for m in nums:
                if m == 6:
                    self.decom = on
                    self.r, self.c = (self.top if on else 0), 0
                elif m == 1049:
                    raise AssertionError("alt-screen switch reached the terminal")
                else:
                    (self.modes.add if on else self.modes.discard)(m)
        elif final == "p" and inter == "!":
            raise AssertionError("DECSTR reached the terminal")

    def lines(self):
        return ["".join(row).rstrip() for row in self.grid]
