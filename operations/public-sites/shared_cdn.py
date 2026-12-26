#!/usr/bin/env python3
"""Verify the immutable shared Navigator and Footer release in each region."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

import yaml


ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "inventory/public-sites.yaml"


def load(path: Path = CATALOG) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["spec"]["sharedShell"]


def assets(shell: dict) -> list[dict]:
    rows = []
    for region, origin in shell["origins"].items():
        for component_name, component in shell["components"].items():
            for filename in component["files"]:
                rows.append({
                    "region": region,
                    "release": shell["release"],
                    "component": component_name,
                    "filename": filename,
                    "url": f"{origin.rstrip('/')}/{component['path'].strip('/')}/{filename}",
                })
    return rows


def verify(row: dict) -> dict:
    request = Request(row["url"], headers={"User-Agent": "re8ch-shared-cdn-verifier/1"})
    with urlopen(request, timeout=20) as response:
        body = response.read(2 * 1024 * 1024)
        status = response.status
        headers = {key.lower(): value for key, value in response.headers.items()}
    if status != 200:
        raise ValueError(f"{row['url']} returned {status}")
    extension = Path(row["filename"]).suffix
    expected_type = "javascript" if extension == ".js" else "text/css"
    content_type = headers.get("content-type", "")
    if expected_type not in content_type:
        raise ValueError(f"{row['url']} returned unsafe MIME type {content_type!r}")
    cache_control = headers.get("cache-control", "").lower()
    if "immutable" not in cache_control or "max-age=31536000" not in cache_control.replace(" ", ""):
        raise ValueError(f"{row['url']} lacks an immutable one-year cache policy")
    return {
        **row,
        "status": status,
        "contentType": content_type,
        "cacheControl": headers.get("cache-control"),
        "contentTypeOptions": headers.get("x-content-type-options"),
        "etag": headers.get("etag"),
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    shell = load(args.catalog)
    if any(token in json.dumps(shell) for token in ("/current", '"dist"')):
        raise SystemExit("shared shell catalog contains a floating CDN path")
    observations = [verify(row) for row in assets(shell)]
    digests: dict[tuple[str, str], set[str]] = {}
    for observation in observations:
        key = (observation["component"], observation["filename"])
        digests.setdefault(key, set()).add(observation["sha256"])
    drifted = [f"{component}/{filename}" for (component, filename), values in digests.items() if len(values) != 1]
    if drifted:
        raise SystemExit("global/China shared shell digest drift: " + ", ".join(drifted))
    payload = {
        "release": shell["release"],
        "assets": observations,
        "verifiedAt": datetime.now(timezone.utc).isoformat(),
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
