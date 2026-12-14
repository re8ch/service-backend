"""Render the operating model and feedback routes from reviewed product metadata."""
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[2]


def registry(sites, profiles):
    managed, external = profiles["sites"], profiles["external"]
    ids = [s["id"] for s in sites]
    if len(ids) != len(set(ids)) or set(ids) != managed.keys() or managed.keys() & external.keys():
        raise ValueError("Product IDs must cover the site catalog exactly once")
    result = {}
    hosts = set()
    aliases = set()
    for key in [*ids, *external]:
        profile = (managed if key in managed else external)[key]
        model = profile["model"]
        if model not in {"open", "shared", "independent", "corporate"}:
            raise ValueError(f"Unknown operating model for {key}")
        if key in managed:
            site = next(s for s in sites if s["id"] == key)
            name, owner = site["displayName"], site["owner"]
            state = site.get("lifecycle", {}).get("state", "active")
            urls = [d["primaryUrl"] for d in site["deployments"]]
        else:
            name, owner, state = profile["name"], profile["owner"], profile["lifecycle"]
            urls = [profile["url"]] if "url" in profile else []
        if not owner or (state == "active" and not urls):
            raise ValueError(f"Missing owner or active website for {key}")
        for url in urls:
            host = urlsplit(url).hostname
            if not host or url.rstrip("/") != f"https://{host}" or host in hosts:
                raise ValueError(f"Invalid or duplicate origin for {key}")
            hosts.add(host)
        community = owner if model == "open" else profile.get("community")
        if model in {"open", "shared"} and not re.fullmatch(r"[\w.-]+/[\w.-]+", community or ""):
            raise ValueError(f"Missing public repository for {key}")
        if model not in {"open", "shared"} and community:
            raise ValueError(f"Unexpected public route for {key}")
        alias = profile.get("analyticsId", key)
        if alias in aliases:
            raise ValueError(f"Duplicate analytics identifier {alias}")
        aliases.add(alias)
        result[key] = dict(name=name, owner=owner, lifecycle=state, model=model,
                           origins=urls, community=community, analyticsId=alias)
    return result


def load():
    def read(file):
        return yaml.safe_load((ROOT / "inventory" / file).read_text(encoding="utf8"))
    return registry(read("public-sites.yaml")["spec"]["sites"], read("product-operations.yaml"))


def report(products):
    yield "| Product ID | Brand | Owner | Lifecycle | Model | Sites | Feedback |"
    yield "|---|---|---|---|---|---|---|"
    for key, entry in products.items():
        sites = " · ".join(f"[{urlsplit(u).hostname}]({u})" for u in entry["origins"])
        links = []
        if entry["community"]:
            base = "https://github.com/" + entry["community"]
            links.extend([f"[Discuss]({base}/discussions)", f"[Issues]({base}/issues)"])
        if entry["model"] == "shared":
            links.append(f"[Private intake](https://github.com/{entry['owner']}/issues/new?template=product-feedback.yml)")
        yield "| " + " | ".join([key, entry["name"], entry["owner"], entry["lifecycle"],
                                 entry["model"], sites or "Unlisted", " · ".join(links) or "Owner managed"]) + " |"


if __name__ == "__main__":
    print("\n".join(report(load())))
