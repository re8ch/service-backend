#!/usr/bin/env python3
"""Acquire one bounded registry session without exposing it to workflow outputs."""

from __future__ import annotations

import argparse
import base64
import json
import os
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path


AUDIENCE = "https://registry.re8ch.com/promotion-executor"


def github_oidc() -> str:
    endpoint = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not endpoint or not bearer:
        raise RuntimeError("GitHub OIDC request environment is unavailable")
    separator = "&" if "?" in endpoint else "?"
    request = urllib.request.Request(endpoint + separator + urllib.parse.urlencode({"audience": AUDIENCE}),
                                     headers={"Authorization": "Bearer " + bearer})
    with urllib.request.urlopen(request, timeout=10) as response:
        value = json.load(response)
    token = value.get("value")
    if not isinstance(token, str) or token.count(".") != 2:
        raise RuntimeError("GitHub OIDC response is invalid")
    return token


def call(endpoint: str, path: str, token: str, body: dict) -> dict:
    request = urllib.request.Request(
        endpoint.rstrip("/") + path, data=json.dumps(body, separators=(",", ":")).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:
        value = json.load(response)
    if not isinstance(value, dict):
        raise RuntimeError("registry promotion broker response is invalid")
    return value


def authorize(endpoint: str, body: dict, token: str) -> str:
    plan = call(endpoint, "/v1/registry-promotions/plan", token, body)
    plan_hash = plan.get("planHash")
    if not isinstance(plan_hash, str) or not plan_hash.startswith("sha256:"):
        raise RuntimeError("registry promotion plan is invalid")
    created = call(endpoint, "/v1/registry-promotions", token, {**body, "planHash": plan_hash})
    reference = created.get("sessionRef")
    if not isinstance(reference, str) or not reference.startswith("promotion://"):
        raise RuntimeError("registry promotion session is invalid")
    return reference.removeprefix("promotion://")


def write_docker_config(directory: Path, registry: str, username: str, token: str) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    encoded = base64.b64encode((username + ":" + token).encode()).decode()
    payload = json.dumps({"auths": {registry: {"auth": encoded}}}, separators=(",", ":")) + "\n"
    handle, temporary = tempfile.mkstemp(prefix="config.", dir=directory)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w") as stream:
            stream.write(payload)
        os.replace(temporary, directory / "config.json")
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--binding-ref", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--target-repository", required=True)
    parser.add_argument("--idempotency-key", required=True)
    parser.add_argument("--docker-config", type=Path, required=True)
    parser.add_argument("--ttl-seconds", type=int, default=600)
    args = parser.parse_args()
    token = github_oidc()
    body = {"bindingRef": args.binding_ref, "source": args.source,
            "targetRepository": args.target_repository, "idempotencyKey": args.idempotency_key,
            "ttlSeconds": args.ttl_seconds}
    session = authorize(args.endpoint, body, token)
    exchanged = call(args.endpoint, f"/v1/registry-promotions/{session}/exchange", token, {})
    if exchanged.get("registry") != "registry.re8ch.com" or exchanged.get("repository") != args.target_repository:
        raise RuntimeError("registry promotion exchange target mismatch")
    username, secret = exchanged.get("username"), exchanged.get("token")
    if not isinstance(username, str) or not isinstance(secret, str):
        raise RuntimeError("registry promotion exchange omitted bounded credential")
    write_docker_config(args.docker_config, exchanged["registry"], username, secret)


if __name__ == "__main__":
    main()
