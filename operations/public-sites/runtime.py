#!/usr/bin/env python3
"""Plan and verify origin receipts and live public-site edge responses."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import socket
import ssl
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import yaml


ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "inventory/public-sites.yaml"


def load_catalog(path: Path = CATALOG) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["spec"]


def select(spec: dict, site_id: str, deployment_id: str) -> tuple[dict, dict, dict]:
    site = next((item for item in spec["sites"] if item["id"] == site_id), None)
    if site is None:
        raise ValueError(f"unknown site: {site_id}")
    deployment = next((item for item in site["deployments"] if item["id"] == deployment_id), None)
    if deployment is None:
        raise ValueError(f"unknown deployment: {site_id}/{deployment_id}")
    return site, deployment, spec["healthProfiles"][site["healthProfile"]]


def matrix(spec: dict, site_id: str | None = None, deployment_id: str | None = None) -> list[dict]:
    rows = []
    for site in spec["sites"]:
        if site_id and site["id"] != site_id:
            continue
        for deployment in site["deployments"]:
            if deployment_id and deployment["id"] != deployment_id:
                continue
            rows.append({
                "site": site["id"],
                "deployment": deployment["id"],
                "url": deployment["primaryUrl"],
                "region": deployment["region"],
            })
    if site_id and not rows:
        raise ValueError(f"unknown deployment selection: {site_id}/{deployment_id or '*'}")
    return rows


def validate_origin_receipt(spec: dict, site_id: str, deployment_id: str, receipt: dict) -> dict:
    _, deployment, _ = select(spec, site_id, deployment_id)
    expected_origin = deployment["origin"]
    required = {
        "schemaVersion": 1,
        "site": site_id,
        "deployment": deployment_id,
        "status": "verified",
    }
    for key, expected in required.items():
        if receipt.get(key) != expected:
            raise ValueError(f"origin receipt {key} must be {expected!r}")
    if receipt.get("origin") != expected_origin:
        raise ValueError("origin receipt does not match reviewed catalog authority")
    revision = receipt.get("revision", "")
    if len(revision) != 40 or any(char not in "0123456789abcdef" for char in revision.lower()):
        raise ValueError("origin receipt revision must be a full Git SHA")
    digest = receipt.get("artifactDigest", "")
    if not digest.startswith("sha256:") or len(digest) != 71:
        raise ValueError("origin receipt artifactDigest must be sha256:<64 hex>")
    if any(char not in "0123456789abcdef" for char in digest[7:].lower()):
        raise ValueError("origin receipt artifactDigest must be hexadecimal")
    entrypoint = receipt.get("entrypoint", {})
    if entrypoint.get("path") != "index.html":
        raise ValueError("origin receipt must read back index.html")
    content_sha = entrypoint.get("sha256", "")
    if len(content_sha) != 64 or any(char not in "0123456789abcdef" for char in content_sha.lower()):
        raise ValueError("origin receipt entrypoint sha256 must be 64 hexadecimal characters")
    return {
        "layer": "origin",
        "site": site_id,
        "deployment": deployment_id,
        "revision": revision,
        "artifactDigest": digest,
        "origin": expected_origin,
        "entrypoint": entrypoint,
        "verifiedAt": receipt.get("verifiedAt"),
    }


def _tls(host: str, port: int) -> dict:
    context = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=12) as raw:
        with context.wrap_socket(raw, server_hostname=host) as wrapped:
            certificate = wrapped.getpeercert()
    expires = datetime.strptime(certificate["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    return {
        "expiresAt": expires.isoformat(),
        "remainingDays": int((expires - datetime.now(timezone.utc)).total_seconds() // 86400),
        "subjectAltNames": [value for kind, value in certificate.get("subjectAltName", ()) if kind == "DNS"],
    }


def _request(url: str, max_redirects: int = 5) -> tuple[int, dict[str, str], bytes, list[dict]]:
    original_host = urlparse(url).hostname
    redirects = []
    current = url
    for _ in range(max_redirects + 1):
        parsed = urlparse(current)
        if parsed.scheme != "https" or parsed.hostname != original_host:
            raise ValueError(f"redirect escaped the reviewed HTTPS hostname: {current}")
        connection = http.client.HTTPSConnection(
            parsed.hostname, parsed.port or 443, timeout=12, context=ssl.create_default_context()
        )
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        connection.request("GET", target, headers={"User-Agent": "re8ch-public-site-runtime/1"})
        response = connection.getresponse()
        body = response.read(2 * 1024 * 1024)
        headers = {key.lower(): value for key, value in response.getheaders()}
        connection.close()
        if response.status not in {301, 302, 307, 308}:
            return response.status, headers, body, redirects
        location = headers.get("location", "")
        if not location:
            raise ValueError(f"redirect from {current} omitted Location")
        if location.startswith("/"):
            location = f"https://{original_host}{location}"
        redirects.append({"status": response.status, "from": current, "to": location})
        current = location
    raise ValueError(f"redirect loop exceeded {max_redirects} hop(s): {url}")


def verify_edge(spec: dict, site_id: str, deployment_id: str) -> dict:
    _, deployment, profile = select(spec, site_id, deployment_id)
    primary = deployment["primaryUrl"].rstrip("/")
    host = urlparse(primary).hostname
    addresses = sorted({item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
    tls = _tls(host, 443)
    if tls["remainingDays"] < 7:
        raise ValueError(f"TLS certificate has only {tls['remainingDays']} day(s) remaining")
    observations = []
    for check in profile["paths"]:
        status, headers, body, redirects = _request(primary + check["path"])
        if status != check["status"]:
            raise ValueError(f"{check['path']} returned {status}, expected {check['status']}")
        content_type = headers.get("content-type", "")
        if expected := check.get("contentTypeContains"):
            if expected.lower() not in content_type.lower():
                raise ValueError(f"{check['path']} content type {content_type!r} does not contain {expected!r}")
        text = body.decode("utf-8", errors="replace")
        if expected := check.get("bodyContains"):
            if expected not in text:
                raise ValueError(f"{check['path']} body does not contain {expected!r}")
        if forbidden := check.get("bodyNotContains"):
            if forbidden in text:
                raise ValueError(f"{check['path']} body contains forbidden {forbidden!r}")
        observations.append({
            "path": check["path"],
            "status": status,
            "contentType": content_type,
            "sha256": hashlib.sha256(body).hexdigest(),
            "bytes": len(body),
            "redirects": redirects,
        })
    return {
        "layer": "edge",
        "site": site_id,
        "deployment": deployment_id,
        "url": deployment["primaryUrl"],
        "region": deployment["region"],
        "addresses": addresses,
        "tls": tls,
        "paths": observations,
        "verifiedAt": datetime.now(timezone.utc).isoformat(),
    }


def emit(payload: dict, output: Path | None) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if output:
        output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    subparsers = parser.add_subparsers(dest="command", required=True)
    plan = subparsers.add_parser("plan")
    plan.add_argument("--site")
    plan.add_argument("--deployment")
    edge = subparsers.add_parser("verify-edge")
    edge.add_argument("--site", required=True)
    edge.add_argument("--deployment", required=True)
    edge.add_argument("--output", type=Path)
    origin = subparsers.add_parser("verify-origin")
    origin.add_argument("--site", required=True)
    origin.add_argument("--deployment", required=True)
    origin.add_argument("--receipt", type=Path)
    origin.add_argument("--output", type=Path)
    args = parser.parse_args()
    spec = load_catalog(args.catalog)
    if args.command == "plan":
        payload = {"include": matrix(spec, args.site, args.deployment)}
        compact = json.dumps(payload, separators=(",", ":"))
        print(compact)
        if output := __import__("os").environ.get("GITHUB_OUTPUT"):
            with open(output, "a", encoding="utf-8") as handle:
                handle.write(f"matrix={compact}\n")
        return
    if args.command == "verify-edge":
        emit(verify_edge(spec, args.site, args.deployment), args.output)
        return
    receipt = json.loads(args.receipt.read_text(encoding="utf-8") if args.receipt else sys.stdin.read())
    emit(validate_origin_receipt(spec, args.site, args.deployment, receipt), args.output)


if __name__ == "__main__":
    main()
