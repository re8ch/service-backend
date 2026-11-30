#!/usr/bin/env python3
"""Repair only the dangling auth frontend record. Run on the approved R640 host."""
import argparse
import base64
import json
import subprocess
import tempfile
import urllib.request

NAME = "auth.re8ch.com"
OLD = "auth.re8ch.com.eo.dnse1.com"
TARGET = "223.159.210.222"
BASE = "https://api.cloudflare.com/client/v4"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    secret = json.loads(subprocess.check_output([
        "sudo", "-n", "k3s", "kubectl", "-n", "qianwen-ops", "get", "secret",
        "cloudflare-pg-dns-controller-secret", "-o", "json"], text=True))["data"]
    token = base64.b64decode(secret["CF_API_TOKEN"]).decode()
    zone = base64.b64decode(secret["CF_ZONE_ID"]).decode()

    def call(method, path, payload=None):
        request = urllib.request.Request(BASE + path, method=method,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
        if not result.get("success"):
            raise RuntimeError("Cloudflare operation failed")
        return result["result"]

    path = f"/zones/{zone}/dns_records"
    records = call("GET", path + "?name=" + NAME)
    if len(records) != 1:
        raise RuntimeError("expected exactly one auth frontend record")
    record = records[0]
    if record["type"] == "A" and record["content"] == TARGET:
        print(json.dumps({"state": "already-restored", "name": NAME}))
        return
    if record["type"] != "CNAME" or record["content"].rstrip(".") != OLD:
        raise RuntimeError("auth frontend record differs from approved preflight")
    desired = {"type": "A", "name": NAME, "content": TARGET, "proxied": True, "ttl": 1,
               "comment": "managed by public-edge external-dns; mail SSO recovery #3700"}
    print(json.dumps({"old": {k: record.get(k) for k in ("id", "type", "name", "content", "comment")},
                      "desired": desired, "execute": args.execute}))
    if not args.execute:
        return
    with tempfile.NamedTemporaryFile(mode="w", prefix="auth-dns-3700-", suffix=".json", delete=False) as snapshot:
        json.dump(record, snapshot)
        snapshot_path = snapshot.name
    call("PUT", path + "/" + record["id"], desired)
    effective = call("GET", path + "/" + record["id"])
    if any(effective.get(key) != desired[key] for key in ("type", "name", "content", "proxied")):
        raise RuntimeError("DNS update readback mismatch; original record is in " + snapshot_path)
    print(json.dumps({"state": "restored", "name": NAME, "snapshot": snapshot_path}))


if __name__ == "__main__":
    main()
