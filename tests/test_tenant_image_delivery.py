"""Check tenant MCP promotion targets the active Cloud SSA source."""

import importlib.util
import re
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "operations/releases/promote_tenant_mcp.py"
spec = importlib.util.spec_from_file_location("promote_tenant_mcp", SCRIPT)
promote = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(promote)


def test_active_source_and_bounded_bundle_share_one_immutable_image():
    image = promote.current_image()
    assert re.fullmatch(
        r"ghcr\.io/re8ch/service-backend-tenant-mcp@sha256:[0-9a-f]{64}", image
    )
    bundle = yaml.safe_load_all(
        (ROOT / "clusters/re8ch/domains/observability-metering/resources.yaml").read_text()
    )
    releases = [item for item in bundle if item.get("kind") == "HelmRelease"]
    active = next(item for item in releases if item["metadata"]["name"] == "birfucate-metering")
    assert active["spec"]["values"]["tenantPlatform"]["tenantAPI"]["image"] == image


def test_promotion_updates_only_the_exact_cloud_ssa_source(tmp_path):
    source = tmp_path / "release.yaml"
    original = (ROOT / "platform/birfucate-metering/release.yaml").read_text()
    source.write_text(original)
    image = "ghcr.io/re8ch/service-backend-tenant-mcp@sha256:" + "a" * 64
    promote.update_image(image, source)
    assert promote.current_image(source) == image
    assert source.read_text().count(image) == 1
    with pytest.raises(ValueError, match="immutable GHCR digest"):
        promote.update_image("tenant-mcp:latest", source)


def test_release_workflow_regenerates_the_bounded_bundle():
    workflow = (ROOT / ".github/workflows/tenant-go-release.yml").read_text()
    assert "operations/releases/promote_tenant_mcp.py --image" in workflow
    assert "operations/releases/compile_domain_bundles.py" in workflow
    assert "platform/birfucate-metering/release.yaml" in workflow
    assert "clusters/re8ch/domains/observability-metering/resources.yaml" in workflow
    assert "Flux syncs this reference" not in workflow
