#!/usr/bin/env python3
"""Project the reviewed public-site catalog for brand-facing consumers."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any

import jsonschema
import yaml


ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "inventory/public-sites.yaml"
SCHEMA = ROOT / "schemas/public-brand-portfolio.schema.json"
SNAPSHOT = ROOT / "operations/public-sites/public-brand-portfolio.json"


def load_validator():
    path = ROOT / "operations/public-sites/validate.py"
    spec = importlib.util.spec_from_file_location("public_site_validator", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def lifecycle(site: dict[str, Any]) -> dict[str, str]:
    declared = site.get("lifecycle")
    if declared is None:
        return {"state": "active", "source": "default"}
    if isinstance(declared, str):
        return {"state": declared, "source": "catalog"}
    return {"state": declared["state"], "source": "catalog"}


def visibility(state: str) -> dict[str, bool]:
    return {
        "products": state in {"active", "preview", "deprecated"},
        "footer": state == "active",
    }


def project(catalog: dict[str, Any], catalog_sha256: str) -> dict[str, Any]:
    brands = []
    display_names: set[str] = set()
    for position, site in enumerate(catalog["spec"]["sites"]):
        display_name = site["displayName"].casefold()
        if display_name in display_names:
            raise AssertionError(f"duplicate display name: {site['displayName']}")
        display_names.add(display_name)

        lifecycle_value = lifecycle(site)
        deployments = [
            {
                "id": deployment["id"],
                "region": deployment["region"],
                "primaryUrl": deployment["primaryUrl"],
                "hostnames": sorted(deployment["hostnames"]),
            }
            for deployment in site["deployments"]
        ]
        deployments.sort(key=lambda item: (item["region"], item["id"]))
        brands.append(
            {
                "id": site["id"],
                "displayName": site["displayName"],
                "position": position,
                "owner": site["owner"],
                "repository": site["repository"]["url"],
                "lifecycle": lifecycle_value,
                "visibility": visibility(lifecycle_value["state"]),
                "locales": {
                    "values": sorted(site.get("locales", [])),
                    "source": "catalog" if "locales" in site else "unavailable",
                },
                "deployments": deployments,
            }
        )

    return {
        "apiVersion": "brand.re8ch.com/v1alpha1",
        "kind": "PublicBrandPortfolio",
        "metadata": {
            "source": "inventory/public-sites.yaml",
            "sourceApiVersion": catalog["apiVersion"],
            "sourceName": catalog["metadata"]["name"],
            "catalogSha256": catalog_sha256,
        },
        "brands": brands,
    }


def render() -> str:
    validator = load_validator()
    raw = CATALOG.read_bytes()
    catalog = yaml.safe_load(raw)
    validator.validate(catalog)
    payload = project(catalog, hashlib.sha256(raw).hexdigest())
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.validate(payload, schema, format_checker=jsonschema.FormatChecker())
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    if args.check and args.write:
        parser.error("--check and --write are mutually exclusive")

    expected = render()
    if args.check:
        assert SNAPSHOT.is_file() and SNAPSHOT.read_text(encoding="utf-8") == expected, (
            "public brand portfolio snapshot is stale"
        )
    elif args.write:
        SNAPSHOT.write_text(expected, encoding="utf-8")
        print(f"Wrote {SNAPSHOT}")
    else:
        print(expected, end="")


if __name__ == "__main__":
    main()
