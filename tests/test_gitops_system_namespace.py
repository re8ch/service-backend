from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def documents(path):
    return [item for item in yaml.safe_load_all(path.read_text()) if item]


def test_gitops_system_is_a_restricted_native_namespace():
    namespace = next(
        item
        for item in documents(ROOT / "clusters/re8ch/namespaces.yaml")
        if item["kind"] == "Namespace" and item["metadata"]["name"] == "gitops-system"
    )
    assert namespace["metadata"]["labels"] == {
        "app.kubernetes.io/part-of": "cloud-gitops",
        "pod-security.kubernetes.io/enforce": "restricted",
    }


def test_flux_webhook_objects_remain_in_the_flux_retirement_cohort():
    control_plane = documents(ROOT / "clusters/re8ch/flux-system/github-control-plane.yaml")
    assert {item["kind"] for item in control_plane} == {"Receiver", "Provider", "Alert"}
    assert all("toolkit.fluxcd.io" in item["apiVersion"] for item in control_plane)

    routes = documents(ROOT / "clusters/re8ch/flux-system/github-webhook-route.yaml")
    route = next(item for item in routes if item["kind"] == "HTTPRoute")
    assert route["spec"]["rules"][0]["backendRefs"][0]["name"] == "webhook-receiver"


def test_native_gitops_events_do_not_reuse_flux_credentials():
    native = documents(ROOT / "clusters/re8ch/components/gitops-events/resources.yaml")
    assert all(
        item["metadata"].get("namespace") in {None, "gitops-events"}
        for item in native
        if item["kind"] != "Namespace"
    )
    component = yaml.safe_load(
        (ROOT / "clusters/re8ch/components/gitops-events/kustomization.yaml").read_text()
    )
    assert component["namespace"] == "gitops-events"
    root = (ROOT / "clusters/re8ch/kustomization.yaml").read_text()
    assert "components/gitops-events" in root
