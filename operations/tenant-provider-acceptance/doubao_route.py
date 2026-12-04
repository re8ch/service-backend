#!/usr/bin/env python3
"""Credential-free reachability probe for the public Doubao adapter route."""

import argparse
import json
import urllib.error
import urllib.request


def post(url, payload):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        response = urllib.request.urlopen(request, timeout=15)
        return response.status, response.read(4096)
    except urllib.error.HTTPError as error:
        return error.code, error.read(4096)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", default="https://tools.service.re8ch.com")
    args = parser.parse_args()
    origin = args.origin.rstrip("/")
    probes = (
        ("auth", "/tenant-native/doubao/auth/fetch-token", {"app_id": "route-probe", "code": "invalid"}),
        ("mcp", "/tenant-native/doubao/mcp", {}),
    )
    for name, path, payload in probes:
        status, body = post(origin + path, payload)
        if status == 404:
            raise SystemExit(f"{name}: route not published (HTTP 404)")
        if status >= 500 and b'\"code\":50300' not in body:
            raise SystemExit(f"{name}: unexpected upstream failure (HTTP {status})")
        print(f"{name}: reachable (HTTP {status})")


if __name__ == "__main__":
    main()
