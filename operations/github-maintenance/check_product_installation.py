#!/usr/bin/env python3
"""Verify all-repository installation coverage without exporting App credentials."""
import argparse
import base64
import json
import os
import subprocess
import tempfile
import time
import urllib.request


def encode(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def validate_installation(installation, role="navigation"):
    if installation["account"]["login"] != "8iops" or installation["repository_selection"] != "all":
        raise RuntimeError("Navigation App must cover all current and future 8iops repositories")
    required = {
        "navigation": ("contents", "issues", "organization_projects"),
        "settings": ("administration",),
    }[role]
    for permission in required:
        if installation.get("permissions", {}).get(permission) not in {"write", "admin"}:
            raise RuntimeError("Navigation installation lacks a required write permission: " + permission)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=("navigation", "settings"), default="navigation")
    args = parser.parse_args()
    now = int(time.time())
    header = encode(b'{"alg":"RS256","typ":"JWT"}')
    payload = encode(json.dumps({"iat": now - 60, "exp": now + 300,
                                 "iss": os.environ["APP_ID"]}).encode())
    signing_input = (header + "." + payload).encode()
    # Key material exists only in the runner's temporary file and is removed on every exit.
    with tempfile.NamedTemporaryFile() as key:
        key.write(os.environ["APP_PRIVATE_KEY"].encode())
        key.flush()
        signed = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key.name], input=signing_input,
            capture_output=True, check=True).stdout
    jwt = signing_input.decode() + "." + encode(signed)
    req = urllib.request.Request(
        "https://api.github.com/orgs/8iops/installation",
        headers={"Authorization": "Bearer " + jwt, "Accept": "application/vnd.github+json",
                 "User-Agent": "product-navigation-installation-check"})
    with urllib.request.urlopen(req, timeout=30) as response:
        installation = json.load(response)
    validate_installation(installation, args.role)
    print("8iops installation covers all current and future repositories; required grants verified.")


if __name__ == "__main__":
    main()
