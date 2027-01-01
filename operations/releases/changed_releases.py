#!/usr/bin/env python3
"""List the main-domain contracts whose desired state differs between two checkouts.

Comparing rendered output, not changed paths, covers every shared kustomize base
and ignores edits that do not reach a release.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

import yaml

from main_domain_profile import replay_matrix

# Admission policies bound what release identities may do; a person starts that release.
MANUAL_RELEASES = {"main-tenant-runtime-platform-bootstrap-admission"}


def automatic_contracts() -> list[str]:
    # The replay matrix already excludes the Catalog, retired releases and
    # releases owned by another repository.
    return [item["contract"] for item in replay_matrix() if item["release-id"] not in MANUAL_RELEASES]


def render(root: Path, source: str) -> bytes:
    return subprocess.run(["kubectl", "kustomize", source], cwd=root, check=True,
                          stdout=subprocess.PIPE).stdout


def desired(root: Path, contract: str, renderer=render) -> tuple[dict, bytes]:
    value = yaml.safe_load((root / contract).read_text())
    return value, renderer(root, value["spec"]["source"]["path"])


def changed(base: Path, head: Path, contracts: list[str], renderer=render) -> list[str]:
    result = []
    for contract in contracts:
        after = desired(head, contract, renderer)
        try:
            before = desired(base, contract, renderer)
        except (FileNotFoundError, subprocess.CalledProcessError):
            before = None  # New release, or a base that never rendered.
        if before != after:
            result.append(contract)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(changed(args.base, Path.cwd(), automatic_contracts())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
