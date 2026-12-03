#!/usr/bin/env python3
"""Advance the reviewed tenant-mcp evidence in the observability authority checkout."""
from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

import yaml

IMAGE = re.compile(r"registry\.re8ch\.com/image/re8ch-tenant-mcp@sha256:[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")
RUN = re.compile(r"https://github\.com/re8ch/service-backend/actions/runs/[1-9][0-9]*")
TENANT_MCP_RELEASE = "observability-chart-birfucate-metering-tenant-infrastructure"


def replace_assignment(text: str, name: str, value: str) -> str:
    pattern = re.compile(rf"^{re.escape(name)}='[^']*'$", re.MULTILINE)
    updated, count = pattern.subn(f"{name}='{value}'", text)
    if count != 1:
        raise RuntimeError(f"expected exactly one {name} assignment, found {count}")
    return updated


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--authority-root", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--release-run", required=True)
    parser.add_argument("--source-revision", required=True)
    args = parser.parse_args()
    if not IMAGE.fullmatch(args.image):
        raise ValueError("image must be the immutable tenant-mcp Harbor reference")
    if not RUN.fullmatch(args.release_run):
        raise ValueError("release-run must be a service-backend Actions run URL")
    if not REVISION.fullmatch(args.source_revision):
        raise ValueError("source-revision must be a full Git commit")

    root = args.authority_root.resolve()
    generator = root / "operations/releases/lock_chart_runtimes.py"
    text = generator.read_text()
    text = replace_assignment(text, "tenant_mcp_image", args.image)
    text = replace_assignment(text, "tenant_mcp_release_run", args.release_run)
    text = replace_assignment(text, "tenant_mcp_source_revision", args.source_revision)
    generator.write_text(text)
    subprocess.run(
        ["python", str(generator), "--release", TENANT_MCP_RELEASE],
        cwd=root,
        check=True,
    )

    contract = root / f"contracts/{TENANT_MCP_RELEASE}.yaml"
    document = yaml.safe_load(contract.read_text())
    release_root = root / document["spec"]["source"]["path"]
    resources = (release_root / "resources.yaml").read_text()
    if args.image not in resources:
        raise RuntimeError("generated tenant-infrastructure release does not consume promoted image")


if __name__ == "__main__":
    main()
