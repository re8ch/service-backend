import importlib.util
from pathlib import Path

import yaml
import pytest

from operations.ci import impact

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location("tenant_select", ROOT / "operations/tenant-conformance/select.py")
SELECTOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SELECTOR)


def manifest():
    return yaml.safe_load((ROOT / "operations/tenant-conformance/modules.yaml").read_text())


def test_private_change_selects_only_module_and_dependency():
    assert SELECTOR.select(manifest(), ["plugins/tenant-observability.yaml"]) == ["tenant-core", "tenant-observability"]


def test_core_change_selects_reverse_dependency_closure():
    selected = SELECTOR.select(manifest(), ["clusters/re8ch/charts/birfucate-metering/crds/tenancy.re8ch.com.yaml"])
    assert selected == ["tenant-byoc", "tenant-core", "tenant-database", "tenant-kubernetes", "tenant-observability", "tenant-registry"]


def test_non_tenant_change_selects_nothing():
    assert SELECTOR.select(manifest(), ["README.md"]) == []



@pytest.mark.parametrize("path", [
    "platform/apps/tenant-mcp/kubernetes.go",
    "platform/apps/tenant-mcp/harbor_tools.go",
    "platform/apps/tenant-mcp/grafana_core.go",
    "platform/apps/tenant-mcp/authoritative_catalog.go",
    "platform/apps/tenant-mcp/catalog_projection.go",
    "platform/apps/tenant-mcp/service_catalog.json",
    "platform/apps/tenant-mcp/new_provider.go",
    "operations/supabase-billing/tenant-runtime-state.sql",
    "operations/supabase-billing/dynamic-mcp-catalog-authority.sql",
    "operations/supabase-billing/tool-publication-authority.sql",
    "operations/tenant-provider-acceptance/run.py",
    "operations/api-conformance/runner.py",
    "operations/mcp-conformance/collections/new-tenant-provider.json",
    ".github/workflows/tenant-go-release.yml",
    ".github/workflows/tenant-provider-contracts.yml",
])
def test_shared_runtime_and_catalog_changes_cannot_silently_skip_tenant_contracts(path):
    config = manifest()
    assert SELECTOR.select(config, [path]) == sorted(config["modules"])
    assert impact.select([path])["jobs"]["tenant-select"] is True
