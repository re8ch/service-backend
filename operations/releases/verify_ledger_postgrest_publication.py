#!/usr/bin/env python3
"""Fail-closed validation and read-only probes for Ledger PostgREST publication."""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
from pathlib import Path
import re
import urllib.error
import urllib.request

import yaml


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = (
    ROOT
    / "clusters/re8ch/components/re8ch-business-namespaces/"
    "re8ch-ledger-postgrest-publication.yaml"
)
SERVICE_NAMES = {"ledger-postgrest-ro", "ledger-postgrest-rw"}
PROBE_CONTRACT = "postgrest-openapi-v1"
EVIDENCE_PATTERN = re.compile(
    r"^https://github\.com/re8ch/service-backend/issues/\d+#issuecomment-\d+$"
)


def documents(path: Path) -> list[dict]:
    return [item for item in yaml.safe_load_all(path.read_text()) if item]


def validate_endpoint_slices(items: list[dict]) -> list[str]:
    errors: list[str] = []
    for item in items:
        labels = item.get("metadata", {}).get("labels", {})
        service = labels.get("kubernetes.io/service-name")
        if item.get("kind") != "EndpointSlice" or service not in SERVICE_NAMES:
            continue
        name = item.get("metadata", {}).get("name", "<unnamed>")
        endpoints = item.get("endpoints") or []
        if len(endpoints) != 1:
            errors.append(f"{name}: Ledger EndpointSlice must contain exactly one endpoint")
            continue
        endpoint = endpoints[0]
        addresses = endpoint.get("addresses") or []
        if len(addresses) != 1:
            errors.append(f"{name}: endpoint must contain exactly one address")
            continue
        try:
            ipaddress.ip_address(addresses[0])
        except ValueError:
            errors.append(f"{name}: endpoint address must be an IP literal")
        if endpoint.get("conditions") != {"ready": True}:
            errors.append(f"{name}: endpoint conditions must be exactly ready=true")
        annotations = item.get("metadata", {}).get("annotations", {})
        if annotations.get("ledger.re8ch.com/health-probe") != PROBE_CONTRACT:
            errors.append(f"{name}: missing independent protocol health contract")
        if not EVIDENCE_PATTERN.fullmatch(
            annotations.get("ledger.re8ch.com/health-evidence", "")
        ):
            errors.append(f"{name}: health evidence must link to one Issue comment")
        checked_at = annotations.get("ledger.re8ch.com/health-checked-at", "")
        try:
            parsed = dt.datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError
        except ValueError:
            errors.append(f"{name}: health-checked-at must be timezone-aware RFC3339")
        expected_target = f"http://{addresses[0]}:3080/ledger"
        if annotations.get("ledger.re8ch.com/health-endpoint") != expected_target:
            errors.append(f"{name}: health evidence endpoint does not match its address")
    return errors


def probe_openapi(base_url: str, timeout: float) -> dict:
    url = base_url.rstrip("/") + "/"
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/openapi+json, application/json", "Cache-Control": "no-cache"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        status = exc.code
    except (OSError, urllib.error.URLError) as exc:
        raise RuntimeError(f"{url}: transport failure: {exc}") from exc
    if status != 200:
        raise RuntimeError(f"{url}: expected HTTP 200, got {status}")
    if "PGRST002" in body:
        raise RuntimeError(f"{url}: PostgREST schema cache is unavailable (PGRST002)")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{url}: response is not JSON") from exc
    if not isinstance(payload, dict) or not ({"openapi", "swagger", "paths"} & payload.keys()):
        raise RuntimeError(f"{url}: response is not a PostgREST OpenAPI document")
    return {"url": url, "status": status, "contract": PROBE_CONTRACT}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--internal-base", help="one candidate, for example http://IP:3080/ledger")
    parser.add_argument("--rw-base", default="https://db-rw.re8ch.com/ledger")
    parser.add_argument("--ro-base", default="https://db-ro.re8ch.com/ledger")
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args()

    errors = validate_endpoint_slices(documents(args.manifest))
    if errors:
        raise SystemExit("\n".join(errors))
    if not args.probe:
        return 0
    if not args.internal_base:
        raise SystemExit("--probe requires exactly one --internal-base candidate")
    evidence = {
        "checkedAt": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "checks": [
            probe_openapi(args.internal_base, args.timeout),
            probe_openapi(args.rw_base, args.timeout),
            probe_openapi(args.ro_base, args.timeout),
        ],
    }
    print(json.dumps(evidence, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
