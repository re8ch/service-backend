#!/usr/bin/env python3
"""Read-only acceptance gate for the PG Catalog to ToolHive cutover.

The hot-reload mode observes a registration performed by a separately approved
workflow. This process never mutates SQL, Catalog state, or Kubernetes state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.parse

from run import AcceptanceError, MCP, request, require


AUTHORIZATION_SERVER = "https://db-rw.re8ch.com/auth/v1"
AGGREGATE = "https://tools.service.re8ch.com/tenant-native/mcp"
CATALOG = "https://catalog-runtime.service.re8ch.com/mcp"
DATABASE = "https://pg-re8ch-mcp.service.re8ch.com/mcp"
LEGACY_RESOURCES = (
    "https://tools.service.re8ch.com/tenant/mcp",
    "https://tools.service.re8ch.com/tenant-plugin/mcp",
    "https://tools.service.re8ch.com/tenant-self-service/mcp",
)
DATABASE_TOOLS = {
    "pg_re8ch_execute_sql",
    "pg_re8ch_list_migrations",
    "pg_re8ch_list_tables",
    "pg_re8ch_migration_apply",
    "pg_re8ch_migration_preview",
}

COMPATIBILITY_TABLES = {
    "admin_database_operations",
    "bindings",
    "cluster_connections",
    "cluster_registrations",
    "collaboration_connections",
    "collaboration_writes",
    "credential_adoptions",
    "credential_redemptions",
    "dynamic_skills",
    "instances",
    "mcp_catalog_heads",
    "mcp_catalog_outbox",
    "mcp_catalog_revisions",
    "operations",
    "received_usage",
    "tool_registrations",
    "usage_outbox",
}


def metadata_url(resource):
    parsed = urllib.parse.urlparse(resource)
    return f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-protected-resource{parsed.path}"


def protected_resource(resource, request_fn=request):
    metadata_endpoint = metadata_url(resource)
    status, _, metadata = request_fn(metadata_endpoint)
    require(status == 200 and isinstance(metadata, dict),
            f"{resource} protected-resource metadata failed (HTTP {status})")
    require(metadata.get("resource") == resource, f"{resource} metadata names a different resource")
    require(metadata.get("authorization_servers") == [AUTHORIZATION_SERVER],
            f"{resource} metadata advertises the wrong authorization server")
    status, headers, _ = request_fn(resource, method="POST", payload={
        "jsonrpc": "2.0", "id": "cutover-auth", "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "re8ch-cutover-acceptance", "version": "1"}},
    }, headers={"Accept": "application/json, text/event-stream"})
    require(status == 401, f"{resource} anonymous initialize returned HTTP {status}")
    challenge = headers.get("WWW-Authenticate") or headers.get("www-authenticate") or ""
    require(f'resource_metadata="{metadata_endpoint}"' in challenge,
            f"{resource} challenge omits its exact protected-resource metadata URL")
    return {"resource": resource, "metadata": metadata_endpoint, "anonymousStatus": status}


def tool_names(mcp):
    value = mcp.call("tools/list", {})
    tools = value.get("tools") if isinstance(value, dict) else None
    require(isinstance(tools, list) and tools, "MCP resource published no tools")
    names = [item.get("name") for item in tools if isinstance(item, dict)]
    require(len(names) == len(tools) and all(isinstance(name, str) and name for name in names),
            "MCP resource published an invalid tool descriptor")
    require(len(names) == len(set(names)), "MCP resource published duplicate tool names")
    return set(names)


def published_name(names, logical):
    matches = [name for name in names if name == logical or name.endswith("_" + logical)]
    require(len(matches) == 1, f"expected exactly one publication of {logical}, found {len(matches)}")
    return matches[0]


def call_tool(mcp, names, logical, arguments):
    result = mcp.call("tools/call", {"name": published_name(names, logical), "arguments": arguments})
    require(isinstance(result, dict) and not result.get("isError"), f"{logical} failed")
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for item in result.get("content") or []:
        if item.get("type") == "text":
            try:
                return json.loads(item["text"])
            except (TypeError, ValueError):
                continue
    raise AcceptanceError(f"{logical} returned no structured JSON result")


def nested_values(value, key):
    found = []
    if isinstance(value, dict):
        for name, item in value.items():
            if name == key:
                found.append(item)
            found.extend(nested_values(item, key))
    elif isinstance(value, list):
        for item in value:
            found.extend(nested_values(item, key))
    return found


def snapshot(names):
    encoded = "\n".join(sorted(names)).encode()
    return {"count": len(names), "sha256": hashlib.sha256(encoded).hexdigest()}


def database_readback(mcp, expected_migration):
    names = tool_names(mcp)
    require(names == DATABASE_TOOLS,
            "PG facade tool set changed: " + ", ".join(sorted(names.symmetric_difference(DATABASE_TOOLS))))
    migrations = call_tool(mcp, names, "pg_re8ch_list_migrations", {})
    require(expected_migration in json.dumps(migrations, sort_keys=True),
            f"migration {expected_migration} is absent from pg-re8ch readback")
    tables = call_tool(mcp, names, "pg_re8ch_list_tables", {})
    tables_json = json.dumps(tables, sort_keys=True)
    missing = sorted(name for name in COMPATIBILITY_TABLES if name not in tables_json)
    require(not missing, "tenant runtime compatibility tables are absent from pg-re8ch readback: " +
            ", ".join(missing))
    projections = ", ".join(
        f"to_regclass('tenant_runtime.{name}')::text AS {name}"
        for name in sorted(COMPATIBILITY_TABLES)
    )
    query = "SELECT current_database() AS database, " + projections
    sql = call_tool(mcp, names, "pg_re8ch_execute_sql", {"query": query})
    sql_json = json.dumps(sql, sort_keys=True)
    unresolved = sorted(name for name in COMPATIBILITY_TABLES
                        if f"tenant_runtime.{name}" not in sql_json)
    require(not unresolved, "read-only SQL did not resolve tenant runtime compatibility tables: " +
            ", ".join(unresolved))
    return {"tools": snapshot(names), "migration": expected_migration,
            "schemaReadback": True, "compatibilityTableCount": len(COMPATIBILITY_TABLES)}


def retirement_check(request_fn=request):
    payload = {"jsonrpc": "2.0", "id": "retirement", "method": "initialize", "params": {}}
    evidence = []
    for resource in LEGACY_RESOURCES:
        status, _, _ = request_fn(resource, method="POST", payload=payload,
                                  headers={"Accept": "application/json, text/event-stream"})
        require(status in (404, 410), f"legacy MCP resource remains published: {resource} (HTTP {status})")
        evidence.append({"resource": resource, "status": status})
    return evidence


def wait_for_hot_reload(mcp_factory, token, tenant, initial, expected, timeout, sleep=time.sleep):
    require(expected not in initial, f"hot-reload marker {expected} was already present in the baseline")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = tool_names(mcp_factory(CATALOG, token, tenant))
        if expected in current:
            require(snapshot(current) != snapshot(initial), "Catalog tool set did not change")
            return current
        sleep(min(5, max(0, deadline - time.monotonic())))
    raise AcceptanceError(f"Catalog did not hot-reload {expected} within {timeout}s")


def run_gate(tenant_token, admin_token, expected_migration, hot_reload_tool="", hot_reload_timeout=300,
             request_fn=request, mcp_factory=MCP, sleep=time.sleep):
    evidence = {"version": 1, "writeOperations": 0, "publicResources": []}
    for resource in (AGGREGATE, CATALOG, DATABASE):
        evidence["publicResources"].append(protected_resource(resource, request_fn))

    catalog_names = tool_names(mcp_factory(CATALOG, tenant_token, "re8ch"))
    aggregate = mcp_factory(AGGREGATE, tenant_token, "re8ch")
    aggregate_names = tool_names(aggregate)
    require(not any(name.startswith("tenant-api-backend_") for name in aggregate_names),
            "ToolHive still publishes tenant-api-backend tools")
    missing = sorted(name for name in catalog_names
                     if name not in aggregate_names and
                     "re8ch-catalog-runtime-backend_" + name not in aggregate_names)
    require(not missing, "ToolHive aggregate is missing Catalog tools: " + ", ".join(missing[:10]))

    capabilities = call_tool(aggregate, aggregate_names, "tenant_capabilities_list", {})
    capability_states = nested_values(capabilities, "databaseState")
    require("unverified" not in capability_states,
            "tenant capability discovery reports an unverified database")
    database_bindings = call_tool(aggregate, aggregate_names, "tenant_kubernetes_get",
                                  {"kind": "databasecredential"})
    database_states = nested_values(database_bindings, "databaseState")
    require(database_states and all(state == "Ready" for state in database_states),
            "tenant database credential is not verified Ready")

    evidence["catalogBaseline"] = snapshot(catalog_names)
    evidence["aggregate"] = snapshot(aggregate_names)
    evidence["databaseStates"] = sorted(set(database_states))
    if hot_reload_tool:
        reloaded = wait_for_hot_reload(mcp_factory, tenant_token, "re8ch", catalog_names,
                                       hot_reload_tool, hot_reload_timeout, sleep)
        deadline = time.monotonic() + hot_reload_timeout
        while True:
            aggregate_names = tool_names(mcp_factory(AGGREGATE, tenant_token, "re8ch"))
            if hot_reload_tool in aggregate_names or "re8ch-catalog-runtime-backend_" + hot_reload_tool in aggregate_names:
                break
            require(time.monotonic() < deadline, "ToolHive did not project the hot-reloaded Catalog tool")
            sleep(min(5, max(0, deadline - time.monotonic())))
        evidence["catalogReloaded"] = snapshot(reloaded)
        evidence["hotReloadTool"] = hot_reload_tool

    database = mcp_factory(DATABASE, admin_token, "admin")
    evidence["database"] = database_readback(database, expected_migration)
    evidence["legacyResources"] = retirement_check(request_fn)
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-migration", default="tenant_runtime_state_v1_2b93741b")
    parser.add_argument("--hot-reload-tool", default="")
    parser.add_argument("--hot-reload-timeout", type=int, default=300)
    parser.add_argument("--evidence-file", default="")
    args = parser.parse_args()
    tenant_token = os.getenv("TENANT_ACCESS_TOKEN", "")
    admin_token = os.getenv("PG_RE8CH_ADMIN_ACCESS_TOKEN", "")
    try:
        require(bool(tenant_token), "TENANT_ACCESS_TOKEN is required")
        require(bool(admin_token), "PG_RE8CH_ADMIN_ACCESS_TOKEN is required")
        evidence = run_gate(tenant_token, admin_token, args.expected_migration,
                            args.hot_reload_tool, args.hot_reload_timeout)
        encoded = json.dumps(evidence, sort_keys=True, indent=2) + "\n"
        if args.evidence_file:
            with open(args.evidence_file, "w", encoding="utf-8") as stream:
                stream.write(encoded)
        print(encoded, end="")
        return 0
    except AcceptanceError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
