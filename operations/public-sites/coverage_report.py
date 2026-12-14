"""Summarize public product signals without logging page content or submitting forms."""
import concurrent.futures
import http.client
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import product_operations as products


def fetch(origin, path):
    connection = http.client.HTTPSConnection(urlsplit(origin).hostname, timeout=8)
    try:
        connection.request("GET", path, headers={"User-Agent": "RE8CH-site-coverage/1"})
        response = connection.getresponse()
        if response.status != 200:
            return ""
        data = response.read(2_000_001)
        return data.decode("utf-8", "replace") if len(data) <= 2_000_000 else ""
    except (OSError, http.client.HTTPException):
        return ""
    finally:
        connection.close()


def sitemap(origin, xml):
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return "check"
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    if root.tag != ns + "urlset":
        return "check"
    urls = [n.findtext(ns + "loc", "").strip() for n in root.findall(ns + "url")]
    if not urls or not all(urls):
        return "check"
    if not all(u.startswith(origin + "/") for u in urls):
        return "cross-host"
    return str(len(set(urls)))


def inspect(item):
    key, origin, community = item
    robots = fetch(origin, "/robots.txt")
    declared = re.findall(r"(?im)^sitemap:[ \t]*(\S+)", robots)
    count = sitemap(origin, fetch(origin, "/sitemap.xml"))
    discovery = fetch(origin, "/llms.txt").lstrip()
    page = fetch(origin, "/")
    if community or not any(marker in page for marker in ("mailto:", "cloudflareinsights.com")):
        page += fetch(origin, "/en/")
    channels = []
    for label, marker in [("Mail", "mailto:"), ("Discuss", "/discussions"), ("Issues", "/issues")]:
        if marker in page:
            channels.append(label)
    scripts = re.findall(r'<script[^>]+src=["\'](/(?:assets/)?client\.js(?:\?[^"\'\s]*)?)["\']', page)
    assets = page + "".join(fetch(origin, p) for p in scripts[:1] if p.isascii() and p.isprintable())
    markers = [name for name, word in [("CF", "cloudflareinsights.com"), ("GA", "googletagmanager.com"),
                                        ("PH", "posthog.com")] if word in assets.lower()]
    return [key, f"[{urlsplit(origin).hostname}]({origin})", count,
            "yes" if origin + "/sitemap.xml" in declared else "check",
            "yes" if discovery.startswith("#") else "check",
            ", ".join(markers) or "—", ", ".join(channels) or "—"]


def main():
    registry = products.load()
    items = [(key, url, p["community"]) for key, p in registry.items()
             if p["lifecycle"] == "active" for url in p["origins"]]
    print("## Public product coverage")
    print("[Discovery evidence](https://github.com/re8ch/service-backend/issues/4915) · "
          "[Feedback review](https://github.com/re8ch/service-backend/issues/4919) · "
          "[Operating status](https://github.com/re8ch/service-backend/issues/4914)\n")
    print("Counts are unique same-host sitemap URLs. Robots checks the sitemap declaration.")
    print("Markers show references in sampled HTML and the first client.js, not traffic or consent.")
    print("A dash means no matching reference in the sample. Verify JavaScript-only pages separately.\n")
    print("| ID | Origin | URLs | Robots | llms.txt | Analytics markers | Feedback markers |")
    print("|---|---|---|---|---|---|---|")
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for row in pool.map(inspect, items):
            print("| " + " | ".join(row) + " |")
    print("\n## Ownership and feedback routes\n")
    print("\n".join(products.report(registry)))


if __name__ == "__main__":
    main()
