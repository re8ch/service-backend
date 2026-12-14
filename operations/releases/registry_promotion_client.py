#!/usr/bin/env python3
"""Acquire one bounded registry session without exposing it to workflow outputs."""

from __future__ import annotations

import argparse
import re
import time
import json
import os
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path


AUDIENCE = "https://registry.re8ch.com/promotion-executor"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("promotion redirects are not permitted")


def open_request(request, timeout):
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def check_broker(endpoint):
    if endpoint.rstrip("/") != AUDIENCE:
        raise RuntimeError("unexpected promotion endpoint")
    with open_request(urllib.request.Request(AUDIENCE + "/healthz"), timeout=10) as response:
        if (response.status != 200 or response.headers.get_content_type() != "application/json"
                or json.loads(response.read(1024)) != {"status": "ok"}):
            raise RuntimeError("promotion service unavailable")


def github_oidc() -> str:
    endpoint = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not endpoint or not bearer:
        raise RuntimeError("GitHub OIDC request environment is unavailable")
    separator = "&" if "?" in endpoint else "?"
    request = urllib.request.Request(endpoint + separator + urllib.parse.urlencode({"audience": AUDIENCE}),
                                     headers={"Authorization": "Bearer " + bearer})
    with open_request(request, timeout=10) as response:
        value = json.load(response)
    token = value.get("value")
    if not isinstance(token, str) or token.count(".") != 2:
        raise RuntimeError("GitHub OIDC response is invalid")
    return token


def call(endpoint: str, path: str, token: str, body: dict) -> dict:
    request = urllib.request.Request(
        endpoint.rstrip("/") + path, data=json.dumps(body, separators=(",", ":")).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"}, method="POST")
    with open_request(request, timeout=15) as response:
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
    if not isinstance(reference, str) or not re.fullmatch(r"promotion://[a-f0-9]{32}", reference):
        raise RuntimeError("registry promotion session is invalid")
    return reference.removeprefix("promotion://")


def write_docker_config(directory: Path, registry: str, token: str) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    stat = directory.lstat()
    if directory.is_symlink() or stat.st_uid != os.geteuid() or stat.st_mode & 0o077:
        raise RuntimeError("private runner directory required")
    payload = json.dumps({"auths": {registry: {"registrytoken": token}}}, separators=(",", ":")) + "\n"
    handle, temporary = tempfile.mkstemp(prefix="config.", dir=directory)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w") as stream:
            stream.write(payload)
        os.link(temporary, directory / "config.json")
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
    check_broker(args.endpoint)
    token = github_oidc()
    body = {"bindingRef": args.binding_ref, "source": args.source,
            "targetRepository": args.target_repository, "idempotencyKey": args.idempotency_key,
            "ttlSeconds": args.ttl_seconds}
    session = authorize(args.endpoint, body, token)
    exchanged = call(args.endpoint, f"/v1/registry-promotions/{session}/exchange", token, {})
    if exchanged.get("registry") != "registry.re8ch.com" or exchanged.get("repository") != args.target_repository:
        raise RuntimeError("registry promotion exchange target mismatch")
    secret = exchanged.get("token")
    expires = exchanged.get("expiresAt")
    if (exchanged.get("tokenType") != "Bearer" or not isinstance(secret, str)
            or not secret or type(expires) is not int or expires <= time.time()
            or expires > time.time() + args.ttl_seconds):
        raise RuntimeError("registry promotion exchange omitted bounded bearer")
    write_docker_config(args.docker_config, exchanged["registry"], secret)


if __name__ == "__main__":
    main()
