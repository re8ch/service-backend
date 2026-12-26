import importlib.util
import json
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "operations/tenant-provider-acceptance/cutover.py"
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("tenant_toolhive_cutover", SCRIPT)
cutover = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cutover)


class FakeMCP:
    def __init__(self, tools, results=None):
        self.tools = tools
        self.results = results or {}

    def call(self, method, params):
        if method == "tools/list":
            return {"tools": [{"name": name, "inputSchema": {"type": "object"}} for name in self.tools]}
        name = params["name"]
        value = self.results[name]
        return {"structuredContent": value}


def resource_request(resource, wrong_auth=False):
    metadata = cutover.metadata_url(resource)

    def fake(url, **kwargs):
        if url == metadata:
            servers = ["https://wrong.invalid"] if wrong_auth else [cutover.AUTHORIZATION_SERVER]
            return 200, {}, {"resource": resource, "authorization_servers": servers}
        return 401, {"WWW-Authenticate": f'Bearer resource_metadata="{metadata}"'}, None

    return fake


def test_protected_resource_binds_exact_rfc9728_metadata_and_auth_server():
    evidence = cutover.protected_resource(cutover.CATALOG, resource_request(cutover.CATALOG))
    assert evidence["anonymousStatus"] == 401
    with pytest.raises(cutover.AcceptanceError, match="wrong authorization server"):
        cutover.protected_resource(cutover.CATALOG, resource_request(cutover.CATALOG, wrong_auth=True))


def test_database_readback_requires_exact_safe_facade_and_schema():
    migration = "tenant_runtime_state_v1_2b93741b"
    table_names = sorted(cutover.COMPATIBILITY_TABLES)
    results = {
        "pg_re8ch_list_migrations": {"migrations": [{"name": migration}]},
        "pg_re8ch_list_tables": {"tables": [f"tenant_runtime.{name}" for name in table_names]},
        "pg_re8ch_execute_sql": {"rows": [{name: f"tenant_runtime.{name}"
                                                   for name in table_names}]},
    }
    evidence = cutover.database_readback(FakeMCP(cutover.DATABASE_TOOLS, results), migration)
    assert evidence["schemaReadback"] is True
    assert evidence["compatibilityTableCount"] == len(table_names)
    with pytest.raises(cutover.AcceptanceError, match="tool set changed"):
        cutover.database_readback(FakeMCP(cutover.DATABASE_TOOLS | {"apply_migration"}, results), migration)


def test_database_readback_rejects_partial_runtime_schema():
    migration = "tenant_runtime_state_v1_2b93741b"
    tables = sorted(cutover.COMPATIBILITY_TABLES - {"dynamic_skills"})
    results = {
        "pg_re8ch_list_migrations": {"migrations": [{"name": migration}]},
        "pg_re8ch_list_tables": {"tables": [f"tenant_runtime.{name}" for name in tables]},
        "pg_re8ch_execute_sql": {"rows": [{name: f"tenant_runtime.{name}" for name in tables}]},
    }
    with pytest.raises(cutover.AcceptanceError, match="dynamic_skills"):
        cutover.database_readback(FakeMCP(cutover.DATABASE_TOOLS, results), migration)


def test_hot_reload_requires_absent_then_new_catalog_tool():
    clients = iter([FakeMCP({"old"}), FakeMCP({"old", "dynamic.new"})])
    reloaded = cutover.wait_for_hot_reload(lambda *_: next(clients), "token", "re8ch", {"old"},
                                           "dynamic.new", 10, sleep=lambda _seconds: None)
    assert reloaded == {"old", "dynamic.new"}
    with pytest.raises(cutover.AcceptanceError, match="already present"):
        cutover.wait_for_hot_reload(lambda *_: None, "token", "re8ch", {"dynamic.new"},
                                    "dynamic.new", 10)


def test_retirement_rejects_any_legacy_publication():
    def retired(_url, **_kwargs):
        return 410, {}, None

    assert all(item["status"] == 410 for item in cutover.retirement_check(retired))

    def one_live(url, **_kwargs):
        return (401 if url.endswith("/tenant/mcp") else 404), {}, None

    with pytest.raises(cutover.AcceptanceError, match="remains published"):
        cutover.retirement_check(one_live)


def test_database_state_requires_ready_not_unverified():
    assert cutover.nested_values({"items": [{"databaseState": "Ready"}]}, "databaseState") == ["Ready"]
    assert cutover.nested_values({"databaseState": "unverified"}, "databaseState") == ["unverified"]


def test_evidence_snapshot_contains_no_credentials():
    value = cutover.snapshot({"b", "a"})
    assert value == {"count": 2, "sha256": "7e18f737311b2dc3b2f269dd78396b0351f14fb66efa879f768cb23181883c78"}
    assert "token" not in json.dumps(value)
