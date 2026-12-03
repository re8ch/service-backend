#!/usr/bin/env python3
"""Read or advance the tenant MCP image in the Cloud SSA source manifest."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "platform/birfucate-metering/release.yaml"
IMAGE_PATTERN = re.compile(
    r"^ghcr\.io/re8ch/service-backend-tenant-mcp@sha256:[0-9a-f]{64}$"
)


def current_image(path: Path = SOURCE) -> str:
    document = yaml.safe_load(path.read_text())
    image = document["spec"]["values"]["tenantPlatform"]["tenantAPI"]["image"]
    if not isinstance(image, str):
        raise ValueError("tenant MCP image must be a string")
    return image


def update_image(image: str, path: Path = SOURCE) -> None:
    if not IMAGE_PATTERN.fullmatch(image):
        raise ValueError("tenant MCP image must be an immutable GHCR digest")
    old = current_image(path)
    text = path.read_text()
    old_line = f"        image: {old}"
    new_line = f"        image: {image}"
    if text.count(old_line) != 1:
        raise ValueError("tenant MCP image source is ambiguous")
    path.write_text(text.replace(old_line, new_line, 1))


def main() -> None:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--image")
    group.add_argument("--print-image", action="store_true")
    args = parser.parse_args()
    if args.print_image:
        print(current_image())
        return
    update_image(args.image)


if __name__ == "__main__":
    main()
