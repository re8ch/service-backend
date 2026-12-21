"""Keep customer image ownership separate from the retired payments release."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "operations/releases/customer-catalog"


def test_customer_catalog_only_targets_existing_container():
    assert yaml.safe_load((SOURCE / "kustomization.yaml").read_text()) == {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "resources": ["resources.yaml"],
    }
    desired = yaml.safe_load((SOURCE / "resources.yaml").read_text())
    container = {
        "name": "catalog",
        "image": "ghcr.io/biziops/catalog@sha256:"
        "7676f00c4d4b39dfb2b23bf00305f2afb4a69acce056c2dc2cb0552c65fb01c0",
    }
    assert desired == {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"namespace": "payments", "name": "re8ch-catalog"},
        "spec": {"template": {"spec": {"containers": [container]}}},
    }
    baseline = ROOT / "clusters/re8ch/components/payments/catalog-runtime.yaml"
    matches = [
        item for item in yaml.safe_load_all(baseline.read_text())
        if item["kind"] == desired["kind"]
        and item["metadata"]["name"] == desired["metadata"]["name"]
        and item["metadata"]["namespace"] == desired["metadata"]["namespace"]
    ]
    assert len(matches) == 1
    containers = matches[0]["spec"]["template"]["spec"]["containers"]
    assert sum(c["name"] == container["name"] for c in containers) == 1


def test_release_uses_existing_customer_deployment_with_exact_handoff():
    name = "main-commerce-billing-customer-catalog"
    path = ROOT / f"contracts/releases/main-domain/{name}.yaml"
    contract = yaml.safe_load(path.read_text())
    assert contract["metadata"]["name"] == name
    spec = contract["spec"]
    assert spec["target"] == {"cluster": "re8ch", "namespace": "payments"}
    assert ROOT / spec["source"]["path"] == SOURCE
    assert spec["authorization"] == {
        "fieldManager": f"re8ch-release/{name}",
        "resources": ["apps/Deployment"],
        "objectNames": ["re8ch-catalog"],
        "allowClusterScoped": False,
        "requireExisting": True,
        "forceConflictObjects": ["apps/Deployment/payments/re8ch-catalog"],
    }
    assert spec["lifecycle"]["prune"] is False
    assert spec["lifecycle"]["deletionAllowlist"] == []
