#!/usr/bin/env python3
"""Resolve a friendly service intent into a deterministic, read-only release plan."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[2]
PROFILES = Path(__file__).with_name("profiles.yaml")
sys.path.insert(0, str(ROOT / "operations/releases"))
from unified_bundle import canonical, digest, normalize_documents, object_identity  # noqa: E402


def validate(value: dict, schema_name: str) -> None:
    schema = json.loads((ROOT / "schemas" / schema_name).read_text())
    jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker()).validate(value)


def safe_repo_path(value: str, *, label: str) -> Path:
    path = (ROOT / value).resolve()
    if ROOT not in path.parents or not path.is_file():
        raise ValueError(f"{label} must be an existing file inside the repository")
    return path


def resolve_profile(service: str, environment: str, profiles_path: Path = PROFILES) -> tuple[str, dict]:
    profiles = yaml.safe_load(profiles_path.read_text()).get("profiles", {})
    environments = profiles.get(service)
    if environments is None:
        raise ValueError(f"unknown service: {service}")
    selected = environments.get(environment)
    if selected is None:
        available = ", ".join(sorted(environments)) or "none"
        raise ValueError(f"unknown environment {environment!r} for {service}; available: {available}")
    if set(selected) != {"contract"}:
        raise ValueError("service profile must contain only a reviewed contract reference")
    return selected["contract"], selected


def render(contract: dict) -> bytes:
    source = contract["spec"]["source"]
    renderer, source_path = source["renderer"], source["path"]
    resolved = (ROOT / source_path).resolve()
    if ROOT not in resolved.parents or not resolved.is_dir():
        raise ValueError("contract source path must be an existing directory inside the repository")
    if renderer != "kustomize":
        raise ValueError(f"renderer {renderer!r} is not supported by the read-only plan entrypoint")
    result = subprocess.run(["kubectl", "kustomize", str(resolved)], check=True, capture_output=True)
    return result.stdout


def build_plan(request: dict, *, profiles_path: Path = PROFILES, rendered: bytes | None = None) -> dict:
    validate(request, "gitops-plan-request.schema.json")
    contract_ref, _ = resolve_profile(request["service"], request["environment"], profiles_path)
    contract_path = safe_repo_path(contract_ref, label="contract")
    contract = yaml.safe_load(contract_path.read_text())
    target = contract["spec"].get("target", {})
    cluster = target.get("cluster")
    if not cluster:
        raise ValueError("reviewed contract must name an explicit target cluster")
    validate(contract, "release-contract.schema.json")
    source = contract["spec"]["source"]
    if source["repository"] != request["source"]["repository"]:
        raise ValueError("source repository does not match the reviewed service profile")
    objects, inventory = normalize_documents(rendered if rendered is not None else render(contract), contract)
    kinds = dict(sorted(Counter(item["kind"] for item in objects).items()))
    body = {
        "apiVersion": "delivery.re8ch.com/gitops-plan/v1alpha1",
        "service": request["service"],
        "environment": request["environment"],
        "source": {**request["source"], "path": source["path"], "renderer": source["renderer"]},
        "release": {"id": contract["metadata"]["name"], "contract": contract_ref,
                    "contractDigest": digest(canonical(contract))},
        "target": {"clusterRef": cluster, "namespace": target["namespace"]},
        "compatibility": {"status": "compatible", "renderer": source["renderer"],
                          "deliveryBoundary": "cloud-ssa-release-contract"},
        "inventoryDigest": digest(canonical(inventory)),
        "inventory": sorted(object_identity(item) for item in objects),
        "summary": {"objectCount": len(objects), "kinds": kinds},
        "mutatesRuntime": False,
    }
    plan_digest = "sha256:" + hashlib.sha256(canonical(body)).hexdigest()
    plan = {**body, "planId": "pln_" + plan_digest.removeprefix("sha256:")[:24], "planDigest": plan_digest}
    validate(plan, "gitops-plan-result.schema.json")
    return plan


def human(plan: dict) -> str:
    kinds = ", ".join(f"{name}={count}" for name, count in plan["summary"]["kinds"].items())
    return "\n".join([
        f"Plan: {plan['planId']}",
        f"Service: {plan['service']} ({plan['environment']})",
        f"Source: {plan['source']['repository']}@{plan['source']['commit']}",
        f"Target: {plan['target']['clusterRef']}/{plan['target']['namespace']}",
        f"Compatibility: {plan['compatibility']['status']} ({plan['compatibility']['renderer']} -> Cloud SSA)",
        f"Objects: {plan['summary']['objectCount']} ({kinds})",
        f"Digest: {plan['planDigest']}",
        "Runtime changes: no (plan only)",
    ])


def current_commit() -> str:
    return subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(prog="gitops plan", description=__doc__)
    parser.add_argument("--service", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--repository", default="re8ch/service-backend")
    parser.add_argument("--source-commit", help="exact source commit (defaults to this checkout's HEAD)")
    parser.add_argument("--rendered", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--output", choices=["human", "json"], default="human")
    args = parser.parse_args()
    try:
        request = {"apiVersion": "delivery.re8ch.com/gitops-plan-request/v1alpha1", "service": args.service,
                   "environment": args.environment,
                   "source": {"repository": args.repository, "commit": args.source_commit or current_commit()}}
        plan = build_plan(request, rendered=args.rendered.read_bytes() if args.rendered else None)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError, jsonschema.ValidationError) as error:
        print(f"gitops plan: {error}", file=sys.stderr)
        return 2
    print(json.dumps(plan, sort_keys=True, separators=(",", ":")) if args.output == "json" else human(plan))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
