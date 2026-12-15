"""CSS-aware structural framing for the terminal reader."""
from __future__ import annotations
import re
from html.parser import HTMLParser
from .web import A, B, Block, C, D, H, N, Run


def parse_css_rules(css_text: str) -> dict[str, dict[str, str]]:
    rules = {}
    cleaned = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    for m in re.finditer(r"([^{}]+)\{([^{}]+)\}", cleaned):
        props = {}
        for decl in m.group(2).split(";"):
            if ":" in decl:
                k, v = decl.split(":", 1); props[k.strip().lower()] = v.strip()
        for sel in m.group(1).split(","):
            sel = sel.strip().lower()
            if sel: rules.setdefault(sel, {}).update(props)
    return rules


class CssOutlineExtractor(HTMLParser):
    LANDMARKS = {"header", "nav", "main", "article", "section", "aside", "footer"}
    HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.css_rules, self.outline, self.landmarks = {}, [], []
        self.in_style, self.style_buf, self.level, self.heading = False, [], 0, []
    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "style": self.in_style, self.style_buf = True, []
        if tag in self.LANDMARKS:
            name = a.get("aria-label") or a.get("id") or tag
            if name not in self.landmarks: self.landmarks.append(name)
        if tag in self.HEADINGS: self.level, self.heading = self.HEADINGS[tag], []
    def handle_endtag(self, tag):
        if tag == "style":
            self.in_style = False
            for k, v in parse_css_rules("".join(self.style_buf)).items(): self.css_rules.setdefault(k, {}).update(v)
        if tag in self.HEADINGS and self.level:
            value = re.sub(r"\s+", " ", "".join(self.heading)).strip()
            if value: self.outline.append((self.level, value))
            self.level, self.heading = 0, []
    def handle_data(self, data):
        if self.in_style: self.style_buf.append(data)
        elif self.level: self.heading.append(data)


def decorate_blocks_with_frame(title, url, blocks, html_source="", width=84, show_outline=True, blocked_ads=0):
    ex = CssOutlineExtractor()
    if html_source:
        try: ex.feed(html_source); ex.close()
        except Exception: pass
    inner = max(24, width - 4)
    out = [Block("pre", False, 0, "", [Run("╭" + "─" * inner + "╮", H, None)], 0)]
    def line(value, style=D):
        out.append(Block("pre", False, 0, "", [Run("│ ", H, None), Run(value[:inner-2].ljust(inner-2), style, None), Run(" │", H, None)], 0))
    line("◈ " + (title or url), B)
    line(f"CSS rules {len(ex.css_rules)} · Sections {len(ex.outline)} · Blocked {blocked_ads}")
    if ex.landmarks: line("Layout: " + " › ".join(ex.landmarks[:5]), C)
    out.append(Block("pre", False, 0, "", [Run("├" + "─" * inner + "┤", H, None)], 0))
    if show_outline and ex.outline:
        line("§ PAGE OUTLINE", H)
        for level, heading in ex.outline[:10]:
            line("  " + "  " * (level-1) + "• " + heading, N if level < 3 else D)
        out.append(Block("pre", False, 0, "", [Run("├" + "─" * inner + "┤", H, None)], 0))
    for block in blocks:
        if block.kind == "hr":
            out.append(Block("pre", block.spaced, 0, "", [Run("├" + "─" * inner + "┤", D, None)], block.zone))
        elif block.runs and block.runs[0].style == H:
            out.append(Block("pre", True, 0, "", [Run("┌" + "─" * inner + "┐", H, None)], block.zone))
            out.append(Block(block.kind, False, 1, "┃ ", block.runs, block.zone))
            out.append(Block("pre", False, 0, "", [Run("└" + "─" * inner + "┘", H, None)], block.zone))
        else:
            out.append(Block(block.kind, block.spaced, block.indent, "│ " + (block.prefix or ""), block.runs, block.zone))
    out.append(Block("pre", True, 0, "", [Run("╰" + "─" * inner + "╯", H, None)], 0))
    return out
