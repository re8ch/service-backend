"""Check that tenant-mcp promotion reaches the actual Cloud SSA authority."""
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_image_lock_is_evidence_and_not_a_kubernetes_resource():
    lock = yaml.safe_load((ROOT / "operations/releases/tenant-mcp-image.yaml").read_text())
    assert lock["kind"] == "ImagePromotionLock"
    assert re.fullmatch(
        r"ghcr\.io/re8ch/service-backend-tenant-mcp@sha256:[0-9a-f]{64}",
        lock["spec"]["source"],
    )
    assert lock["spec"]["targetRepository"] == "registry.re8ch.com/image/re8ch-tenant-mcp"
    assert lock["spec"]["deliveryAuthority"] == {
        "repository": "siren-observer/observability-gitops",
        "workflow": ".github/workflows/static-release.yml",
        "contract": "contracts/observability-chart-birfucate-metering-tenant-infrastructure.yaml",
    }
    root = yaml.safe_load((ROOT / "clusters/re8ch/kustomization.yaml").read_text())
    assert "flux-system/tenant-mcp-image.yaml" not in root["resources"]
    assert not (ROOT / "clusters/re8ch/flux-system/tenant-mcp-image.yaml").exists()
    assert not (ROOT / "clusters/re8ch/tenant-mcp-image/image.yaml").exists()
    assert not (ROOT / "clusters/re8ch/tenant-mcp-image/kustomization.yaml").exists()


def test_release_text_names_cloud_ssa_and_never_claims_flux_consumes_lock():
    build = (ROOT / ".github/workflows/tenant-go-release.yml").read_text()
    promote = (ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text()
    assert "bounded Cloud SSA" in build
    assert "Flux syncs this reference" not in build
    assert "siren-observer/observability-gitops" in promote
    assert "gh workflow run static-release.yml" in promote
    assert "contract=contracts/observability-chart-birfucate-metering-tenant-infrastructure.yaml" in promote
