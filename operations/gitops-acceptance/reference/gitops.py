#!/usr/bin/env python3
"""Reference executable used only to self-verify the acceptance contract."""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def request(method, path, body=None):
    base = os.environ.get("GITOPS_CLOUD_URL")
    if not base:
        raise ValueError("GITOPS_CLOUD_URL is required")
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        message = json.load(error).get("error", "cloud request rejected")
        raise ValueError(message) from None


def parser():
    root = argparse.ArgumentParser(prog="gitops")
    commands = root.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--file", type=Path, required=True)
    plan.add_argument("--target", required=True)
    plan.add_argument("--output", choices=["json"], required=True)
    apply = commands.add_parser("apply")
    apply.add_argument("--plan", required=True)
    apply.add_argument("--output", choices=["json"], required=True)
    status = commands.add_parser("status")
    status.add_argument("operation_id")
    status.add_argument("--output", choices=["json"], required=True)
    rollback = commands.add_parser("rollback")
    rollback.add_argument("release_id")
    rollback.add_argument("--to", required=True)
    rollback.add_argument("--approval")
    rollback.add_argument("--output", choices=["json"], required=True)
    return root


def main():
    args = parser().parse_args()
    if args.command == "plan":
        result = request("POST", "/plans", {"declaration": json.loads(args.file.read_text()), "target": args.target})
    elif args.command == "apply":
        result = request("POST", "/operations", {"planId": args.plan})
    elif args.command == "status":
        result = request("GET", "/operations/" + args.operation_id)
    else:
        result = request("POST", "/rollbacks", {"releaseId": args.release_id, "digest": args.to, "approval": args.approval})
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({
            "error": str(error),
            "guidance": "Check the target and immutable plan, then run gitops plan again.",
        }, sort_keys=True), file=sys.stderr)
        raise SystemExit(1)
