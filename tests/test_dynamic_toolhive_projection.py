from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]


def test_dynamic_catalog_keeps_one_gitops_owned_toolhive_projection():
    objects = list(yaml.safe_load_all((ROOT / "platform/connectool/release.yaml").read_text()))
    release = next(item for item in objects if item and item.get("kind") == "HelmRelease")
    publication = next(
        item for item in release["spec"]["values"]["toolhive"]["publications"]
        if item["name"] == "re8ch-native"
    )
    assert publication["workloads"] == [
        {"name": "re8ch-catalog-runtime-backend"},
        {"name": "mobile-control-gateway-backend"},
    ]
    assert publication["operational"]["listChanged"]["disabledWorkloads"] == []


def test_postgresql_catalog_schema_has_transactional_projection_primitives():
    schema = (ROOT / "operations/supabase-billing/dynamic-mcp-catalog-authority.sql").read_text()
    assert "create table if not exists bifurcate.mcp_server_revisions" in schema
    assert "create table if not exists bifurcate.mcp_active_revisions" in schema
    assert "create table if not exists bifurcate.mcp_catalog_outbox" in schema
    assert "claim_mcp_catalog_projection_events" in schema
    assert "ack_mcp_catalog_projection_event" in schema


def test_authority_contract_forbids_per_tool_crds():
    contract = (ROOT / "operations/toolhive-catalog/DYNAMIC-PROJECTION.md").read_text()
    assert "do not create Kubernetes" in contract
    assert "must never apply a per-tool ToolHive CRD" in contract
    assert "bounded Cloud SSA executor" in contract
    assert "official Supabase or a reviewed PostgreSQL MCP" in contract
    assert "generic tenant PostgreSQL provisioner is not Ready" in contract
    assert "does not copy or reimplement" in contract


def test_catalog_contract_reuses_official_upstream_mcp_implementations():
    contract = (ROOT / "operations/toolhive-catalog/DYNAMIC-CATALOG-AUTHORITY.md").read_text()
    assert "official upstream MCP such as Supabase/PostgreSQL" in contract
    assert "must not fork or reimplement its tools" in contract
