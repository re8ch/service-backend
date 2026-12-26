#!/usr/bin/env python3
"""Advance the reviewed supply-chain worker in the observability authority."""
from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

import yaml

IMAGE = re.compile(r"registry\.re8ch\.com/image/re8ch-harbor-supply-chain@sha256:[0-9a-f]{64}")
RUN = re.compile(r"https://github\.com/re8ch/service-backend/actions/runs/[1-9][0-9]*")
REVISION = re.compile(r"[0-9a-f]{40}")
OLD_IMAGE = re.compile(r"registry\.re8ch\.com/image/re8ch-harbor-supply-chain@sha256:[0-9a-f]{64}")
RELEASE = "observability-domain-tenant-infrastructure"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--authority-root", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--release-run", required=True)
    parser.add_argument("--source-revision", required=True)
    args = parser.parse_args()
    if not IMAGE.fullmatch(args.image):
        raise ValueError("image must be the immutable supply-chain Harbor reference")
    if not RUN.fullmatch(args.release_run):
        raise ValueError("release-run must be a service-backend Actions run URL")
    if not REVISION.fullmatch(args.source_revision):
        raise ValueError("source-revision must be a full Git commit")

    root = args.authority_root.resolve()
    declaration = root / "clusters/re8ch/resources.yaml"
    text = declaration.read_text()
    updated, count = OLD_IMAGE.subn(args.image, text)
    if count != 1:
        raise RuntimeError(f"expected exactly one supply-chain image, found {count}")
    declaration.write_text(updated)
    subprocess.run(
        ["python", "operations/releases/compile_domain.py"],
        cwd=root,
        check=True,
    )
    contract = yaml.safe_load((root / f"contracts/{RELEASE}.yaml").read_text())
    resources = root / contract["spec"]["source"]["path"] / "resources.yaml"
    if args.image not in resources.read_text():
        raise RuntimeError("generated release does not consume promoted image")


if __name__ == "__main__":
    main()
