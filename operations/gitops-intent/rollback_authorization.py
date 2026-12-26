#!/usr/bin/env python3
"""Verify a cloud-signed rollback authorization against current accepted state."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
from pathlib import Path

import yaml

from plan import canonical, validate


def verify(
    authorization: dict,
    key: bytes,
    *,
    state_configmap: dict | None = None,
    contract: dict | None = None,
    now: dt.datetime | None = None,
) -> dict:
    validate(authorization, "gitops-rollback-authorization.schema.json")
    unsigned = {
        key: value for key, value in authorization.items() if key != "signature"
    }
    expected = (
        "hmac-sha256:" + hmac.new(key, canonical(unsigned), hashlib.sha256).hexdigest()
    )
    if not hmac.compare_digest(expected, authorization["signature"]):
        raise ValueError("rollback authorization signature is invalid")
    current = now or dt.datetime.now(dt.timezone.utc)
    issued = dt.datetime.fromisoformat(authorization["issuedAt"])
    expires = dt.datetime.fromisoformat(authorization["expiresAt"])
    if (
        current < issued - dt.timedelta(seconds=30)
        or current >= expires
        or expires - issued > dt.timedelta(minutes=10)
    ):
        raise ValueError("rollback authorization is stale or has an invalid lifetime")
    if state_configmap is not None:
        state = json.loads(
            state_configmap.get("data", {}).get("accepted-state.json", "{}")
        )
        validate(state, "release-accepted-state.schema.json")
        if (
            state["releaseId"] != authorization["releaseId"]
            or state.get("clusterRef") != authorization["clusterRef"]
            or state.get("clusterBindingDigest") != authorization["bindingDigest"]
            or state["sequence"] != authorization["sourceSequence"]
        ):
            raise ValueError(
                "rollback authorization does not bind the current cluster state"
            )
        candidate = next(
            (
                entry
                for entry in state.get("history", [])
                if entry["appliedDigest"] == authorization["artifactDigest"]
            ),
            None,
        )
        if not candidate or any(
            candidate[field] != authorization[field]
            for field in ("bundleReference", "payloadDigest", "inventoryDigest")
        ):
            raise ValueError("rollback artifact is not in accepted signed history")
    if contract is not None:
        if (
            contract["metadata"]["name"] != authorization["releaseId"]
            or contract["spec"]["target"]["cluster"] != authorization["clusterRef"]
        ):
            raise ValueError(
                "rollback authorization does not match the reviewed contract"
            )
    return authorization


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--authorization", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--state-configmap", type=Path)
    parser.add_argument("--contract", type=Path)
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args()
    authorization = json.loads(args.authorization.read_text())
    state = (
        json.loads(args.state_configmap.read_text()) if args.state_configmap else None
    )
    contract = yaml.safe_load(args.contract.read_text()) if args.contract else None
    verified = verify(
        authorization,
        args.key_file.read_bytes(),
        state_configmap=state,
        contract=contract,
    )
    result = {
        "reference": verified["bundleReference"],
        "digest": verified["artifactDigest"],
        "payload-digest": verified["payloadDigest"],
        "inventory-digest": verified["inventoryDigest"],
        "approval-ref": verified["approvalRef"],
        "source-operation-id": verified["sourceOperationId"],
    }
    if args.github_output:
        with args.github_output.open("a") as output:
            for key, value in result.items():
                output.write(f"{key}={value}\n")
    else:
        print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
