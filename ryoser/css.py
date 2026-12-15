"""Safe, deliberately small CSS interpreter for the terminal reader.

No CSS is executed. External stylesheets are fetched by web.py under a strict byte
and file-count budget. This module only understands selectors/declarations useful
for text layout, typography, visibility, colour and box edges.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Iterable
from urllib.parse import urljoin, urlparse

MAX_STYLESHEETS = 4
MAX_CSS_BYTES = 48 * 1024
MAX_CSS_FILE_BYTES = 20 * 1024
MAX_RULES = 800
ALLOWED = frozenset({
    "color", "background", "background-color", "font-weight", "font-style",
    "text-decoration", "border", "border-color", "border-style", "border-width",
    "border-top", "border-bottom", "border-left", "border-right", "border-radius",
    "display", "visibility", "opacity", "padding", "padding-left", "margin",
    "font-size", "line-height", "white-space", "list-style-type",
})


def parse_declarations(source: str) -> dict:
    out = {}
    for part in (source or "").split(";"):
        if ":" not in part:
            continue
        key, value = part.split(":", 1)
        key, value = key.strip().lower(), value.strip()
        value = re.sub(r"\s*!important\s*$", "", value, flags=re.I).strip()
        is_custom_property = bool(re.fullmatch(r"--[\w-]+", key))
        if (key in ALLOWED or is_custom_property) and value and len(value) <= 160:
            # Ignore anything that can trigger resource loads or script-like behaviour.
            if "url(" in value.lower() or "expression(" in value.lower() or "javascript:" in value.lower():
                continue
            out[key] = value
    return out


def parse_stylesheets(source: str) -> list:
    source = re.sub(r"/\*.*?\*/", "", source or "", flags=re.S)
    rules = []
    order = 0
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", source):
        selector_text, body = match.group(1).strip(), match.group(2)
        if selector_text.startswith("@"):
            continue
        decl = parse_declarations(body)
        if not decl:
            continue
        for selector in selector_text.split(","):
            selector = selector.strip()
            if selector and len(selector) <= 180:
                rules.append((selector, decl, order))
                order += 1
        if len(rules) >= MAX_RULES:
            break
    return rules


class _Collector(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.inline = []
        self.stylesheets = []
        self._style = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag.lower() == "style":
            media = (a.get("media") or "all").lower()
            if media in ("all", "screen", "(prefers-color-scheme: dark)", "(prefers-color-scheme: light)"):
                self._style = True
        elif tag.lower() == "link":
            rel = set((a.get("rel") or "").lower().split())
            typ = (a.get("type") or "text/css").lower()
            media = (a.get("media") or "all").lower()
            href = (a.get("href") or "").strip()
            if "stylesheet" in rel and "alternate" not in rel and "css" in typ and href and media in ("all", "screen"):
                target = urljoin(self.base_url, href)
                p = urlparse(target)
                if p.scheme in ("http", "https") and p.netloc and target not in self.stylesheets:
                    self.stylesheets.append(target)

    def handle_endtag(self, tag):
        if tag.lower() == "style":
            self._style = False

    def handle_data(self, data):
        if self._style and data:
            self.inline.append(data)


def collect_sources(html: str, base_url: str) -> tuple[str, list[str]]:
    collector = _Collector(base_url)
    try:
        collector.feed(html)
        collector.close()
    except Exception:
        pass
    return "\n".join(collector.inline)[:MAX_CSS_BYTES], collector.stylesheets[:MAX_STYLESHEETS]


def _compound_match(compound: str, node: tuple[str, dict]) -> bool:
    tag, attrs = node
    compound = compound.strip()
    if not compound or compound == "*":
        return True
    # Dynamic states do not exist in a reader; :root maps to the document element.
    is_root = bool(re.search(r":root\b", compound, flags=re.I))
    if is_root and tag.lower() != "html":
        return False
    compound = re.sub(r":(?:root|hover|active|focus|visited|link|before|after|first-child|last-child|nth-child\([^)]*\))", "", compound, flags=re.I)
    tag_match = re.match(r"^[a-zA-Z][\w-]*", compound)
    if tag_match and tag.lower() != tag_match.group(0).lower():
        return False
    for ident in re.findall(r"#([\w-]+)", compound):
        if attrs.get("id", "") != ident:
            return False
    classes = set((attrs.get("class") or "").split())
    for cls in re.findall(r"\.([\w-]+)", compound):
        if cls not in classes:
            return False
    for attr, op, value in re.findall(r"\[([\w:-]+)\s*(=|\*=|\^=|\$=)?\s*[\"']?([^\] \"']*)[\"']?\]", compound):
        actual = attrs.get(attr.lower())
        if actual is None:
            return False
        if op == "=" and actual != value:
            return False
        if op == "*=" and value not in actual:
            return False
        if op == "^=" and not actual.startswith(value):
            return False
        if op == "$=" and not actual.endswith(value):
            return False
    return True


def specificity(selector: str) -> tuple[int, int, int]:
    selector = re.sub(r"::?[\w-]+(?:\([^)]*\))?", "", selector)
    ids = len(re.findall(r"#[\w-]+", selector))
    classes = len(re.findall(r"\.[\w-]+|\[[^]]+\]", selector))
    tags = len(re.findall(r"(?:^|[ >+~])([a-zA-Z][\w-]*)", selector))
    return ids, classes, tags


def matches(selector: str, ancestry: list[tuple[str, dict]]) -> bool:
    """Match a small safe subset of CSS selectors against the open element path."""
    if not ancestry or "+" in selector or "~" in selector:
        return False
    tokens = re.sub(r"\s*>\s*", " > ", selector.strip()).split()
    parts, combinators, pending = [], [], None
    for token in tokens:
        if token == ">":
            pending = ">"
        else:
            if parts:
                combinators.append(pending or " ")
            parts.append(token)
            pending = None
    if not parts or not _compound_match(parts[-1], ancestry[-1]):
        return False
    pos = len(ancestry) - 2
    for i in range(len(parts) - 2, -1, -1):
        if combinators[i] == ">":
            if pos < 0 or not _compound_match(parts[i], ancestry[pos]):
                return False
            pos -= 1
        else:
            found = False
            while pos >= 0:
                if _compound_match(parts[i], ancestry[pos]):
                    found = True
                    pos -= 1
                    break
                pos -= 1
            if not found:
                return False
    return True


_VAR = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*?))?\s*\)", re.I)
_INHERITED = frozenset({"color", "font-weight", "font-style", "text-decoration",
                        "font-size", "line-height", "white-space", "list-style-type"})


def _cascade(path: list[tuple[str, dict]], rules: list) -> dict:
    matched = []
    for selector, decl, order in rules:
        if matches(selector, path):
            matched.append((specificity(selector), order, decl))
    matched.sort(key=lambda item: (item[0], item[1]))
    out = {}
    for _spec, _order, decl in matched:
        out.update(decl)
    return out


def _expand_vars(value: str, variables: dict) -> str | None:
    """Resolve CSS custom properties with bounded expansion and safe fallbacks."""
    current = value
    for _ in range(8):
        if not _VAR.search(current):
            return current

        def replace(match):
            name, fallback = match.group(1), match.group(2)
            replacement = variables.get(name)
            if replacement is None:
                replacement = (fallback or "").strip()
            return replacement

        updated = _VAR.sub(replace, current)
        if updated == current:
            break
        current = updated
    # Cycles, unresolved variables and deeply nested expressions are ignored.
    return None if _VAR.search(current) else current


def resolve(ancestry: list[tuple[str, dict]], rules: list, inline: str = "") -> dict:
    """Resolve the supported cascade, including inherited --custom properties."""
    if not ancestry:
        return {}
    variables = {}
    inherited = {}
    # CSS custom properties and selected text properties inherit. Compute them
    # ancestor-by-ancestor so a child can override a variable without rewriting
    # a parent's already-computed color.
    for end in range(1, len(ancestry)):
        path = ancestry[:end]
        node_decl = _cascade(path, rules)
        node_decl.update(parse_declarations(path[-1][1].get("style", "")))
        variables.update({k: v for k, v in node_decl.items() if k.startswith("--")})
        for key in _INHERITED:
            if key not in node_decl:
                continue
            value = _expand_vars(node_decl[key], variables)
            if value and not any(token in value.lower() for token in ("url(", "expression(", "javascript:")):
                inherited[key] = value

    out = _cascade(ancestry, rules)
    out.update(parse_declarations(inline))
    variables.update({k: v for k, v in out.items() if k.startswith("--")})
    resolved = dict(inherited)
    for key, value in out.items():
        if key.startswith("--"):
            continue
        value = _expand_vars(value, variables)
        if not value:
            continue
        # Recheck after substitution so a custom property cannot smuggle in a
        # resource URL or executable CSS construct.
        lowered = value.lower()
        if "url(" in lowered or "expression(" in lowered or "javascript:" in lowered:
            continue
        resolved[key] = value
    return resolved


NAMED = {
    "black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0),
    "green": (0, 128, 0), "blue": (0, 0, 255), "yellow": (255, 255, 0),
    "orange": (255, 165, 0), "purple": (128, 0, 128), "gray": (128, 128, 128),
    "grey": (128, 128, 128), "silver": (192, 192, 192), "maroon": (128, 0, 0),
    "navy": (0, 0, 128), "teal": (0, 128, 128), "aqua": (0, 255, 255),
    "fuchsia": (255, 0, 255), "lime": (0, 255, 0), "olive": (128, 128, 0),
    "rebeccapurple": (102, 51, 153),
}


def color(value: str):
    value = (value or "").strip().lower()
    if value in NAMED:
        return NAMED[value]
    if value in ("transparent", "currentcolor", "inherit", "initial", "unset"):
        return None
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", value)
    if m:
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    m = re.fullmatch(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*[\d.]+)?\s*\)", value)
    if m:
        return tuple(max(0, min(255, int(m.group(i)))) for i in (1, 2, 3))
    return None


def _bg(decl: dict):
    value = decl.get("background-color") or decl.get("background") or ""
    if not value or "gradient(" in value.lower():
        return None
    direct = color(value)
    if direct:
        return direct
    # Shorthand backgrounds may include repeat/position tokens; recover a plain
    # CSS colour token without attempting to interpret images or gradients.
    for token in re.findall(r"#[0-9a-fA-F]{3,8}|[a-zA-Z]+|rgba?\([^)]*\)", value):
        found = color(token)
        if found:
            return found
    return None


def _has_border(decl: dict) -> bool:
    return any(decl.get(k, "").strip().lower() not in ("", "none", "0", "0px", "hidden")
               for k in ("border", "border-top", "border-bottom", "border-left", "border-right"))


def border_color(decl: dict):
    explicit = color(decl.get("border-color", ""))
    if explicit:
        return explicit
    for key in ("border", "border-top", "border-bottom", "border-left", "border-right"):
        value = decl.get(key, "")
        for token in re.findall(r"#[0-9a-fA-F]{3,8}|[a-zA-Z]+|rgba?\([^)]*\)", value):
            found = color(token)
            if found:
                return found
    return None


def build_terminal_theme(rules: list) -> dict:
    """Extract inherited and role-specific colours from common site selectors."""
    defaults = {
        "site_text": (None, None, ""), "site_heading": (None, None, "1"),
        "site_link": (None, None, "4"), "site_code": (None, None, ""),
        "site_muted": (None, None, "2"), "site_panel": (None, None, ""),
        "site_border": (None, None, ""),
    }

    def declarations(path):
        return resolve(path, rules)

    root_path = [("html", {})]
    body_path = root_path + [("body", {})]
    inherited = declarations(root_path)
    inherited.update(declarations(body_path))
    # Backgrounds and borders are not inherited in CSS; only typography/foreground
    # properties flow from the page root into semantic terminal roles.
    for non_inherited in ("background", "background-color", "border", "border-color",
                          "border-style", "border-width", "border-top", "border-bottom",
                          "border-left", "border-right"):
        inherited.pop(non_inherited, None)
    probes = {
        "site_text": [body_path],
        "site_heading": [body_path + [(tag, {})] for tag in ("h1", "h2", "h3")],
        "site_link": [body_path + [("a", {})]],
        "site_code": [body_path + [(tag, {})] for tag in ("pre", "code")],
        "site_muted": [body_path + [("small", {})],
                       body_path + [("span", {"class": "muted"})],
                       body_path + [("span", {"class": "secondary"})]],
        "site_panel": [body_path + [("article", {})],
                       body_path + [("article", {"class": "card"})]] + [
            body_path + [("div", {"class": cls})] for cls in ("card", "panel", "content")],
    }

    out = {}
    for key, paths in probes.items():
        merged = dict(inherited)
        # Site role properties inherit body/root colour and typography; explicit element rules win.
        role_rules = []
        for selector, decl, order in rules:
            if any(matches(selector, path) for path in paths):
                role_rules.append((specificity(selector), order, decl))
        role_rules.sort(key=lambda item: (item[0], item[1]))
        for _spec, _order, decl in role_rules:
            merged.update(decl)
        fg = color(merged.get("color", ""))
        bg = _bg(merged)
        flags = defaults[key][2]
        if merged.get("font-weight", "").lower() in ("bold", "600", "700", "800", "900"):
            flags = "1"
        if merged.get("font-style", "").lower() == "italic":
            flags = (flags + ";3").strip(";")
        if merged.get("text-decoration", "").lower().startswith("underline"):
            flags = (flags + ";4").strip(";")
        if fg or bg or flags != defaults[key][2]:
            out[key] = (fg, bg, flags)
    border_color_value = None
    for _selector, decl, _order in rules:
        candidate = border_color(decl) if _has_border(decl) else None
        if candidate:
            border_color_value = candidate
    if border_color_value:
        out["site_border"] = (border_color_value, None, "")
    return out


def element_hidden(decl: dict) -> bool:
    return (decl.get("display", "").strip().lower() == "none" or
            decl.get("visibility", "").strip().lower() == "hidden" or
            decl.get("opacity", "1").strip() in ("0", "0.0"))


def element_has_box(tag: str, decl: dict, depth: int) -> bool:
    if depth >= 2 or tag not in {"div", "section", "article", "main", "aside", "nav", "blockquote", "table", "figure", "fieldset"}:
        return False
    return _has_border(decl) or _bg(decl) is not None


def role_style(tag: str, decl: dict, attrs: dict | None = None) -> int | None:
    attrs = attrs or {}
    classes = set((attrs.get("class") or "").split())
    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return 8
    if tag == "a":
        return 9
    if tag in ("pre", "code", "kbd", "samp"):
        return 11
    if tag == "small" or classes.intersection({"muted", "secondary", "text-muted"}) or             decl.get("opacity", "1") not in ("1", "1.0", "") or decl.get("font-size", "") in ("smaller", "x-small", "small"):
        return 10
    if element_has_box(tag, decl, 0):
        return 12
    if decl.get("color") or _bg(decl) or decl.get("font-weight") or decl.get("font-style"):
        return 7
    return None
