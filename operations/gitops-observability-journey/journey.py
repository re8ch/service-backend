#!/usr/bin/env python3
"""Observe one real Grafana recovery and emit redacted runtime evidence."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import yaml


ROOT = Path(__file__).resolve().parents[2]
PROFILE_PATH = Path(__file__).with_name("profile.yaml")


class JourneyError(RuntimeError):
    pass


def load_profile(path: Path = PROFILE_PATH) -> dict:
    profile = yaml.safe_load(path.read_text())
    schema = json.loads((ROOT / "schemas/gitops-runtime-journey-profile.schema.json").read_text())
    jsonschema.Draft202012Validator(schema).validate(profile)
    return profile


def load_mcp_class():
    source = ROOT / "operations/tenant-provider-acceptance/run.py"
    spec = importlib.util.spec_from_file_location("tenant_provider_acceptance", source)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module.MCP


def logical_tool(name: str) -> str:
    prefix = "tenant-api-backend_"
    return name[len(prefix):] if name.startswith(prefix) else name


def functional_probe(profile: dict, *, mcp_url: str, token: str, tenant: str) -> dict:
    if not token or not tenant:
        raise JourneyError("TENANT_ACCESS_TOKEN and TENANT_REF are required")
    mcp = load_mcp_class()(mcp_url, token, tenant)
    listed = mcp.call("tools/list", {})
    tools = {logical_tool(item["name"]): item["name"] for item in listed.get("tools", [])}
    tool = profile["spec"]["functionalProbe"]["tool"]
    if tool not in tools:
        raise JourneyError(f"tenant MCP does not publish {tool}")
    result = mcp.call("tools/call", {"name": tools[tool], "arguments": {}})
    if result.get("isError"):
        raise JourneyError(f"{tool} failed")
    content = result.get("structuredContent")
    if not isinstance(content, dict):
        raise JourneyError(f"{tool} returned no structured result")
    expected = profile["spec"]["functionalProbe"]
    matches = []
    for item in content.get("instances", []):
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        service_class = spec.get("serviceClass") or item.get("serviceClass") or item.get("service_class")
        phase = status.get("phase") or item.get("phase") or item.get("observed_phase")
        if service_class == expected["serviceClass"] and phase == expected["phase"]:
            matches.append(item)
    if len(matches) != 1:
        raise JourneyError(f"expected exactly one Ready Grafana instance, found {len(matches)}")
    item = matches[0]
    resource_ref = item.get("resourceRef") or item.get("resource_ref")
    if not isinstance(resource_ref, str) or not resource_ref.startswith(f"service://{tenant}/"):
        raise JourneyError("Ready Grafana instance has no tenant-owned resourceRef")
    return {
        "status": "passed",
        "probe": "tenant-mcp/service_instance_list/observability.grafana.v1",
        "tenantRef": tenant,
        "resourceRef": resource_ref,
        "observedAt": int(time.time()),
    }


def status_stream(binary: str, operation_id: str) -> list[dict]:
    result = subprocess.run(
        [binary, "status", operation_id, "--wait", "--output", "jsonl"],
        text=True, capture_output=True, timeout=900,
        env={**os.environ, "KUBECONFIG": "/does/not/exist"},
    )
    if result.returncode:
        raise JourneyError(result.stderr.strip() or "gitops status failed")
    try:
        return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    except json.JSONDecodeError as error:
        raise JourneyError("gitops status returned invalid JSONL") from error


def verify_stream(profile: dict, values: list[dict], operation_id: str, expected_digest: str) -> dict:
    expected_phases = profile["spec"]["status"]["phases"]
    phases = [item.get("phase") for item in values]
    cursor = 0
    for phase in phases:
        if cursor < len(expected_phases) and phase == expected_phases[cursor]:
            cursor += 1
    if cursor != len(expected_phases):
        raise JourneyError(f"status did not reach ordered phases {expected_phases}: {phases}")
    final = values[-1] if values else {}
    receipt = final.get("receipt") or {}
    target = profile["spec"]["target"]
    required = {"source", "clusterRef", "operationId", "observedDigest", "bindingDigest", "observedAt"}
    if required - receipt.keys():
        raise JourneyError("healthy status has an incomplete cluster receipt")
    if receipt["source"] != "cluster" or receipt["clusterRef"] != target["clusterRef"]:
        raise JourneyError("receipt is not bound to the reviewed target cluster")
    if receipt["operationId"] != operation_id or receipt["observedDigest"] != expected_digest:
        raise JourneyError("receipt operation or digest does not match the request")
    return {
        "operationId": operation_id,
        "digest": expected_digest,
        "clusterRef": receipt["clusterRef"],
        "bindingDigest": receipt["bindingDigest"],
        "observedAt": receipt["observedAt"],
        "phases": expected_phases,
    }


def run(args) -> dict:
    profile = load_profile(args.profile)
    forward = verify_stream(profile, status_stream(args.gitops_bin, args.operation), args.operation, args.digest)
    probe = functional_probe(profile, mcp_url=args.mcp_url, token=os.getenv("TENANT_ACCESS_TOKEN", ""),
                             tenant=os.getenv("TENANT_REF", ""))
    rollback = verify_stream(profile, status_stream(args.gitops_bin, args.rollback_operation),
                             args.rollback_operation, args.previous_healthy_digest)
    rollback_probe = functional_probe(profile, mcp_url=args.mcp_url,
                                      token=os.getenv("TENANT_ACCESS_TOKEN", ""), tenant=os.getenv("TENANT_REF", ""))
    return {
        "apiVersion": "evidence.re8ch.com/gitops-runtime-journey/v1alpha1",
        "profile": profile["metadata"]["name"],
        "service": profile["spec"]["service"],
        "environment": profile["spec"]["environment"],
        "target": profile["spec"]["target"],
        "forward": {**forward, "functional": probe},
        "rollback": {**rollback, "functional": rollback_probe},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=PROFILE_PATH)
    parser.add_argument("--gitops-bin", required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--rollback-operation", required=True)
    parser.add_argument("--previous-healthy-digest", required=True)
    parser.add_argument("--mcp-url", default="https://tools.service.re8ch.com/tenant-plugin/mcp")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    try:
        evidence = run(args)
    except (JourneyError, OSError, subprocess.SubprocessError, jsonschema.ValidationError) as error:
        print(f"observability journey: {error}", file=sys.stderr)
        return 2
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n"
    if args.evidence:
        args.evidence.write_text(encoded)
    print(encoded, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
