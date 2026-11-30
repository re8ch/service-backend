#!/usr/bin/env python3
"""Repair the reviewed tenant runtime bootstrap and platform web OAuth cutover.

The production workflow supplies short-lived pg-identity tokens. This client
never prints tokens, client secrets, SQL results, or credential material.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from run import AcceptanceError, MCP, require


ROOT = Path(__file__).resolve().parents[2]
AGGREGATE = "https://tools.service.re8ch.com/tenant-native/mcp"
DATABASE = "https://pg-re8ch-mcp.service.re8ch.com/mcp"
MIGRATION_NAME = "tenant_runtime_state_v1_2b93741b"
MIGRATION_PATH = ROOT / "operations/supabase-billing/tenant-runtime-state.sql"
SERVICES = ("harbor", "grafana")


def call_tool(mcp, name, arguments):
    result = mcp.call("tools/call", {"name": name, "arguments": arguments})
    require(isinstance(result, dict) and not result.get("isError"), f"{name} failed")
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for item in result.get("content") or []:
        if item.get("type") == "text":
            try:
                value = json.loads(item["text"])
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                return value
    raise AcceptanceError(f"{name} returned no structured JSON result")


def require_tools(mcp, expected):
    listed = mcp.call("tools/list", {})
    names = {item.get("name") for item in listed.get("tools", []) if isinstance(item, dict)}
    missing = sorted(set(expected) - names)
    require(not missing, "required tools are not published: " + ", ".join(missing))


def apply_runtime_bootstrap(admin_token, approval_id, idempotency_key, *, mcp_factory=MCP):
    database = mcp_factory(DATABASE, admin_token, "admin")
    require_tools(database, {"pg_re8ch_migration_preview", "pg_re8ch_migration_apply"})
    query = MIGRATION_PATH.read_text(encoding="utf-8")
    preview = call_tool(database, "pg_re8ch_migration_preview", {
        "name": MIGRATION_NAME, "query": query,
    })
    plan_hash = preview.get("planHash")
    require(isinstance(plan_hash, str) and len(plan_hash) == 64,
            "migration preview returned no valid planHash")
    applied = call_tool(database, "pg_re8ch_migration_apply", {
        "name": MIGRATION_NAME,
        "query": query,
        "planHash": plan_hash,
        "approvalId": approval_id,
        "idempotencyKey": idempotency_key,
    })
    return {
        "name": MIGRATION_NAME,
        "planHash": plan_hash,
        "applied": True,
        "idempotentReplay": bool(applied.get("idempotentReplay", False)),
    }


def repair_oauth(re8ch_token, admin_token, operation_prefix, *, mcp_factory=MCP):
    tenant = mcp_factory(AGGREGATE, re8ch_token, "re8ch")
    admin = mcp_factory(AGGREGATE, admin_token, "admin")
    require_tools(tenant, {"oauth_application_register_platform_service"})
    require_tools(admin, {
        "platform_service_openoauth_credential_project",
        "platform_harbor_openoauth_reconcile",
    })
    evidence = {}
    for service in SERVICES:
        registered = call_tool(tenant, "oauth_application_register_platform_service", {
            "service": service,
            "operationKey": f"{operation_prefix}-{service}",
        })
        credential_ref = registered.get("credentialRef")
        require(isinstance(credential_ref, str) and credential_ref.startswith("credential://open-oauth/re8ch/"),
                f"{service} registration returned no reviewed credential reference")
        preview = call_tool(admin, "platform_service_openoauth_credential_project", {
            "service": service, "credentialRef": credential_ref,
        })
        plan_hash = preview.get("planHash")
        require(isinstance(plan_hash, str) and len(plan_hash) == 64,
                f"{service} projection returned no valid planHash")
        projected = call_tool(admin, "platform_service_openoauth_credential_project", {
            "service": service,
            "credentialRef": credential_ref,
            "apply": True,
            "planHash": plan_hash,
        })
        require(projected.get("applied") is True, f"{service} credential was not projected")
        evidence[service] = {
            "applicationId": registered.get("applicationId"),
            "credentialRef": credential_ref,
            "projectionTarget": registered.get("projectionTarget"),
            "projectionPlanHash": plan_hash,
            "projected": True,
        }

    preview = call_tool(admin, "platform_harbor_openoauth_reconcile", {})
    plan_hash = preview.get("planHash")
    require(isinstance(plan_hash, str) and len(plan_hash) == 64,
            "Harbor reconcile returned no valid planHash")
    reconciled = call_tool(admin, "platform_harbor_openoauth_reconcile", {
        "apply": True, "planHash": plan_hash,
    })
    require(reconciled.get("applied") is True and reconciled.get("verified") is True,
            "Harbor did not retain the reviewed OIDC configuration")
    evidence["harbor"]["reconcilePlanHash"] = plan_hash
    evidence["harbor"]["verified"] = True
    return evidence


def run(re8ch_token, admin_token, approval_id, idempotency_key, operation_prefix, *, mcp_factory=MCP):
    require(bool(re8ch_token), "TENANT_ACCESS_TOKEN is required")
    require(bool(admin_token), "PG_RE8CH_ADMIN_ACCESS_TOKEN is required")
    require(approval_id.startswith("https://github.com/re8ch/service-backend/issues/"),
            "approval must be a service-backend Issue URL")
    return {
        "version": 1,
        "credentialMaterialReturned": False,
        "migration": apply_runtime_bootstrap(
            admin_token, approval_id, idempotency_key, mcp_factory=mcp_factory),
        "oauth": repair_oauth(
            re8ch_token, admin_token, operation_prefix, mcp_factory=mcp_factory),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval-id", required=True)
    parser.add_argument("--idempotency-key", required=True)
    parser.add_argument("--operation-prefix", required=True)
    parser.add_argument("--evidence-file", required=True)
    args = parser.parse_args()
    try:
        evidence = run(
            os.getenv("TENANT_ACCESS_TOKEN", ""),
            os.getenv("PG_RE8CH_ADMIN_ACCESS_TOKEN", ""),
            args.approval_id,
            args.idempotency_key,
            args.operation_prefix,
        )
        Path(args.evidence_file).write_text(json.dumps(evidence, sort_keys=True, indent=2) + "\n",
                                            encoding="utf-8")
        print(json.dumps({"status": "complete", "evidenceFile": args.evidence_file}, sort_keys=True))
        return 0
    except (AcceptanceError, OSError) as exc:
        print(f"FAIL {exc}", file=os.sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
