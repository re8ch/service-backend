#!/usr/bin/env python3
"""Check product web pages against the MUST rules in design/docs/website.md.

Usage: check_site.py URL [URL ...]   (exit 1 when any MUST rule fails)

Fetches each page as static HTML (no JavaScript), so it sees what crawlers
and agents see. Site-wide files (sitemap.xml, robots.txt, llms.txt) are read
once per origin.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.error
import urllib.request
from html.parser import HTMLParser

LANGS = {"en", "zh-CN"}
AGENT = "re8ch-design-check/1"


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lang = None
        self.theme_lock = None
        self.title = ""
        self.meta: dict[str, list[dict]] = {}
        self.links: list[dict] = []
        self.jsonld: list[str] = []
        self.h1 = 0
        self._in = None

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang")
            self.theme_lock = a.get("data-theme-lock")
        elif tag == "meta":
            key = a.get("name") or a.get("property")
            if key:
                self.meta.setdefault(key, []).append(a)
        elif tag == "link":
            self.links.append(a)
        elif tag == "h1":
            self.h1 += 1
        elif tag == "title":
            self._in = "title"
        elif tag == "script" and a.get("type") == "application/ld+json":
            self._in = "ld"
            self.jsonld.append("")

    def handle_endtag(self, tag):
        if tag in ("title", "script"):
            self._in = None

    def handle_data(self, data):
        if self._in == "title":
            self.title += data
        elif self._in == "ld":
            self.jsonld[-1] += data


def fetch(url: str) -> tuple[int, str]:
    request = urllib.request.Request(url, headers={"User-Agent": AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError) as exc:
        return 0, ""


def content(page: Page, key: str) -> str:
    return (page.meta.get(key) or [{}])[0].get("content", "")


def check_page(html: str) -> list[tuple[str, bool, str]]:
    p = Page()
    p.feed(html)
    hreflang = {l.get("hreflang") for l in p.links if l.get("rel") == "alternate" and l.get("hreflang")}
    rels = {l.get("rel") for l in p.links}
    schemes = content(p, "color-scheme").split()
    theme_media = " ".join(m.get("media", "") for m in p.meta.get("theme-color", []))
    ld_ok = True
    try:
        ld_ok = bool(p.jsonld) and all(json.loads(block) for block in p.jsonld)
    except ValueError:
        ld_ok = False
    return [
        ("lang", p.lang in LANGS, f"html lang={p.lang!r}"),
        ("hreflang", {"en", "zh-CN", "x-default"} <= hreflang, f"alternates={sorted(x for x in hreflang if x)}"),
        ("color-scheme", "light" in schemes and "dark" in schemes, f"color-scheme={' '.join(schemes) or 'missing'}"),
        ("theme-color", "light" in theme_media and "dark" in theme_media, "theme-color per scheme" if theme_media.strip() else "theme-color has no media"),
        ("no-theme-lock", not p.theme_lock, f"data-theme-lock={p.theme_lock}" if p.theme_lock else "not locked"),
        ("title", bool(p.title.strip()), p.title.strip()[:60]),
        ("description", bool(content(p, "description")), "meta description"),
        ("canonical", "canonical" in rels, "link rel=canonical"),
        ("open-graph", all(content(p, k) for k in ("og:title", "og:description", "og:url", "og:type")), "og:*"),
        ("twitter", bool(content(p, "twitter:card")), "twitter:card"),
        ("json-ld", ld_ok, f"{len(p.jsonld)} block(s)"),
        ("one-h1", p.h1 == 1, f"h1 count={p.h1}"),
    ]


def check_origin(origin: str) -> list[tuple[str, bool, str]]:
    _, sitemap = fetch(f"{origin}/sitemap.xml")
    status, robots = fetch(f"{origin}/robots.txt")
    llms, _ = fetch(f"{origin}/llms.txt")
    return [
        ("sitemap", "<urlset" in sitemap, "sitemap.xml"),
        ("sitemap-hreflang", "hreflang=" in sitemap, "xhtml:link alternates"),
        ("robots", status == 200 and "sitemap:" in robots.lower(), "robots.txt points to sitemap"),
        ("llms.txt (SHOULD)", llms == 200, f"HTTP {llms}"),
    ]


def main(urls: list[str]) -> int:
    failed = 0
    origins: list[str] = []
    print("| page | rule | result | detail |\n|---|---|---|---|")
    for url in urls:
        status, html = fetch(url)
        results = [("http", status == 200, f"HTTP {status}")] + (check_page(html) if html else [])
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in origins:
            origins.append(origin)
            results += check_origin(origin)
        for rule, ok, detail in results:
            should = "(SHOULD)" in rule
            failed += 0 if ok or should else 1
            print(f"| {url} | {rule} | {'pass' if ok else ('warn' if should else 'FAIL')} | {detail} |")
    print(f"\n{failed} MUST failure(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
