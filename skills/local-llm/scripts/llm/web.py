"""Search and fetch for the local model, and the envelope everything retrieved goes in."""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from html.parser import HTMLParser
from typing import Any, Dict, List

AGENT = "local-llm-skill/1"
MAX_BYTES = 2 * 1024 * 1024
MARKER = re.compile(r"<<<\s*(START|END)\b", re.I)


class Refused(Exception):
    pass


def envelope(body: str, source: str, truncated: bool = False) -> str:
    """Wrap one retrieved item. The id is made after the text is in hand, so nothing in it can name it."""
    def clean(text: str) -> str:
        previous = None
        while text != previous:  # removing one marker must not join the pieces of another
            previous, text = text, MARKER.sub("<<removed-marker>>", text)
        return text

    ident = str(uuid.uuid4())
    source = clean(" ".join(source.split()))
    return (f"<<<START {ident}>>> source={source} truncated={'yes' if truncated else 'no'}\n"
            f"{clean(body)}\n<<<END {ident}>>>")


# -- only the public internet ---------------------------------------------------------
def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    mapped = getattr(ip, "ipv4_mapped", None)
    ip = mapped or ip
    return ip.is_global and not ip.is_multicast


def check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Refused(f"only http and https addresses can be fetched, not {url!r}")
    try:
        found = socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP)
    except (OSError, ValueError) as e:
        raise Refused(f"cannot resolve {parts.hostname}: {e}")
    if not all(is_public(f[4][0]) for f in found):
        raise Refused(f"{parts.hostname} is on this machine or a private network, which is not fetched")


def _guard(sock: socket.socket) -> None:
    """Check who was actually reached, in case the name resolved differently the second time."""
    if not is_public(sock.getpeername()[0]):
        sock.close()
        raise Refused("the connection reached a private address")


class _HTTP(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        _guard(self.sock)


class _HTTPS(http.client.HTTPSConnection):
    def connect(self) -> None:
        super().connect()
        _guard(self.sock)


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTP, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPS, req)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def opener() -> urllib.request.OpenerDirector:
    # No proxy: through one, the address checks would see the proxy and not the site.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _HTTPHandler(), _HTTPSHandler(), _Redirects())


# -- pages ------------------------------------------------------------------------------
class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "section", "article"}
    HIDDEN = {"script", "style", "noscript", "template", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: List[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.HIDDEN and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(data)


def html_to_text(html: str) -> str:
    p = _Text()
    p.feed(html)
    p.close()
    lines = (" ".join(ln.split()) for ln in "".join(p.out).splitlines())
    return "\n".join(ln for ln in lines if ln)


def fetch(url: str, max_chars: int = 20000) -> str:
    check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "text/html,text/*,application/json"})
    try:
        response = opener().open(req, timeout=30)
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            raise Refused(f"this Python could not verify the certificate of {url}, so it was not fetched. "
                          "A newer Python usually can.")
        raise
    with response as r:
        kind = r.headers.get_content_type()
        if not (kind.startswith("text/") or kind.endswith(("json", "xml", "javascript"))):
            raise Refused(f"{kind} is not text")
        raw = r.read(MAX_BYTES + 1)
        text = raw[:MAX_BYTES].decode(r.headers.get_content_charset() or "utf-8", "replace")
        final = r.geturl()
    if kind == "text/html":
        text = html_to_text(text)
    max_chars = max(500, min(int(max_chars), 100000))
    return envelope(text[:max_chars], final, len(text) > max_chars or len(raw) > MAX_BYTES)


# -- search -------------------------------------------------------------------------------
class _Lite(HTMLParser):
    """Results on lite.duckduckgo.com: a.result-link followed by td.result-snippet."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: List[Dict[str, str]] = []
        self.field = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "a" and "result-link" in classes:
            self.results.append({"url": real_url(a.get("href") or ""), "title": "", "snippet": ""})
            self.field = "title"
        elif tag == "td" and "result-snippet" in classes and self.results:
            self.field = "snippet"

    def handle_endtag(self, tag):
        if (tag == "a" and self.field == "title") or (tag == "td" and self.field == "snippet"):
            self.field = ""

    def handle_data(self, data):
        if self.field:
            self.results[-1][self.field] += data


def real_url(href: str) -> str:
    """DuckDuckGo links go through a redirector that carries the address in `uddg`."""
    parts = urllib.parse.urlsplit(href)
    if parts.path.startswith("/l/"):
        return urllib.parse.parse_qs(parts.query).get("uddg", [href])[0]
    return "https:" + href if href.startswith("//") else href


def parse_lite(status: int, html: str) -> List[Dict[str, str]]:
    p = _Lite()
    p.feed(html)
    p.close()
    results = [r for r in p.results if "duckduckgo.com/y.js" not in r["url"]]  # adverts
    if not results and (status == 202 or "anomaly" in html):
        raise Refused("DuckDuckGo is asking for proof of a human, probably after too many searches. "
                      "Wait a while, or set up SearXNG with `install searxng`.")
    return results


def search(query: str, max_results: int = 8, searxng: str = "") -> List[str]:
    """One envelope per hit."""
    max_results = max(1, min(int(max_results), 20))
    if searxng:
        url = f"{searxng}/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=30) as r:
            hits: List[Dict[str, Any]] = json.load(r).get("results", [])
        found = [{"url": h.get("url", ""), "title": h.get("title", ""), "snippet": h.get("content", "")} for h in hits]
    else:
        url = "https://lite.duckduckgo.com/lite/?" + urllib.parse.urlencode({"q": query})
        with opener().open(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=30) as r:
            found = parse_lite(r.status, r.read(MAX_BYTES).decode("utf-8", "replace"))
    return [envelope(f"{' '.join(h['title'].split())}\n{' '.join(h['snippet'].split())}", h["url"])
            for h in found[:max_results]]
