"""Small, offline-first content blocker for Ryoser's static reader.

The reader never executes page JavaScript or loads images, so this module focuses on
removing ad/trackers embedded in returned HTML and filtering known ad destinations.
It deliberately does not download remote filter lists or make background requests.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

# Exact host names and suffixes. This is intentionally a conservative built-in list:
# false positives are worse than a missed advert in a text reader.
BLOCKED_HOSTS = frozenset({
    "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "adservice.google.com", "pagead2.googlesyndication.com", "adnxs.com",
    "adsrvr.org", "adform.net", "adroll.com", "serving-sys.com",
    "taboola.com", "outbrain.com", "mgid.com", "revcontent.com",
    "criteo.com", "criteo.net", "rubiconproject.com", "pubmatic.com",
    "openx.net", "smartadserver.com", "sharethrough.com",
    "33across.com", "media.net", "casalemedia.com", "lijit.com",
    "scorecardresearch.com", "quantserve.com", "exelator.com",
    "hotjar.com", "clarity.ms", "segment.io", "segment.com",
    "amplitude.com", "mixpanel.com", "optimizely.com", "newrelic.com",
    "nr-data.net", "facebook.net", "connect.facebook.net",
    "analytics.google.com", "googletagmanager.com", "google-analytics.com",
})

AD_MARKERS = re.compile(
    r"(?:^|[-_\s])(?:ad|ads|advert|advertisement|advertising|sponsor|sponsored|"
    r"promoted|promo|outbrain|taboola|doubleclick|googlead|adslot|adunit|"
    r"ad-container|ad-wrapper|ad-banner|ad-frame|tracking-pixel)(?:$|[-_\s])",
    re.I,
)

# Elements/roles that are unambiguously advertising or recommendation widgets.
AD_TAGS = frozenset({"amp-ad"})


def _host_matches(host: str, domains=()) -> bool:
    host = (host or "").lower().rstrip(".")
    candidates = set(BLOCKED_HOSTS)
    candidates.update(str(x).lower().strip().strip(".") for x in (domains or ()) if str(x).strip())
    return any(host == domain or host.endswith("." + domain) for domain in candidates)


def blocked_host(host: str, domains=()) -> bool:
    return _host_matches(host, domains)


def blocked_url(url: str, domains=()) -> bool:
    try:
        return _host_matches(urlparse(url).hostname or "", domains)
    except ValueError:
        return False


def ad_element(tag: str, attrs: dict, keywords=()) -> bool:
    """Return True only for high-confidence ad/trackers containers."""
    tag = (tag or "").lower()
    if tag in AD_TAGS:
        return True
    role = (attrs.get("aria-label") or "").strip()
    if role and AD_MARKERS.search(role):
        return True
    if (attrs.get("data-ad") is not None or attrs.get("data-ad-slot") is not None or
            attrs.get("data-ad-client") is not None or attrs.get("data-google-query-id") is not None):
        return True
    identity = " ".join((attrs.get("id") or "", attrs.get("class") or "",
                         attrs.get("name") or "", attrs.get("data-testid") or ""))
    # Match token boundaries so words such as "address" or "header" are not hidden.
    if AD_MARKERS.search(identity):
        return True
    lowered = identity.lower()
    return any(str(k).lower() in lowered for k in (keywords or ()) if str(k))


# Compatibility helper for 0.7 code and scripts that imported clean_html directly.
from html.parser import HTMLParser
from urllib.parse import urljoin


class _Cleaner(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
            "param", "source", "track", "wbr"}

    def __init__(self, base_url: str, domains=(), keywords=()):
        super().__init__(convert_charrefs=False)
        self.base_url, self.domains, self.keywords = base_url, tuple(domains or ()), tuple(keywords or ())
        self.out, self.skip, self.blocked = [], 0, 0

    def _blocked(self, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if ad_element("div", a, self.keywords):
            return True
        for key in ("src", "href", "data-src", "action"):
            value = a.get(key, "")
            if value and blocked_url(urljoin(self.base_url, value), self.domains):
                return True
        return False

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if tag.lower() not in self.VOID:
                self.skip += 1
            return
        if self._blocked(attrs):
            self.blocked += 1
            if tag.lower() not in self.VOID:
                self.skip = 1
            return
        self.out.append(self.get_starttag_text() or f"<{tag}>")

    def handle_startendtag(self, tag, attrs):
        if not self.skip and self._blocked(attrs):
            self.blocked += 1
        elif not self.skip:
            self.out.append(self.get_starttag_text() or f"<{tag}/>")

    def handle_endtag(self, tag):
        if self.skip:
            self.skip -= 1
        else:
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)

    def handle_entityref(self, name):
        if not self.skip:
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if not self.skip:
            self.out.append(f"&#{name};")


def clean_html(html: str, base_url: str = "", domains=None, keywords=None) -> tuple[str, int]:
    parser = _Cleaner(base_url, domains, keywords)
    try:
        parser.feed(html or "")
        parser.close()
        return "".join(parser.out), parser.blocked
    except Exception:
        return html, 0
