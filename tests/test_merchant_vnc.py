import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/releases"))
from merchant.vnc import render
import platform_root_initial as initial


def test_vnc_authority():
    network, access = "initial-vnc-network", "initial-vnc-access"
    for profile in (network, access):
        assert profile in initial.CREATE_ONLY_PROFILES
        assert initial.EXACT_APPROVALS[profile] == "issue://re8ch/service-backend/6080"
        with pytest.raises(ValueError, match="window"):
            initial.vnc_preflight(None, profile, "audit://another-owner")
    docs = {d["kind"]: d for p in (network, access) for d in initial.objects(p)}
    assert docs["Role"]["rules"] == [{"verbs": ["get"], "apiGroups": ["subresources.kubevirt.io"],
                                     "resources": ["virtualmachineinstances/vnc"],
                                     "resourceNames": ["catalog-662f6c7993fb8e3fe5802b98"]}]
    assert docs["RoleBinding"]["subjects"] == [
        {"kind": "ServiceAccount", "name": "merchant-portal", "namespace": "re8ch-merchant"}]
    policy = docs["CiliumNetworkPolicy"]["spec"]
    assert policy["endpointSelector"]["matchLabels"]["k8s:merchant.re8ch.com/vnc-pilot"] == "agent001"
    assert policy["egress"] == [{"toEntities": ["kube-apiserver"], "toPorts": [
        {"ports": [{"port": "6443", "protocol": "TCP"}], "serverNames": ["kubernetes.default.svc"]}]}]


def test_vnc_projection():
    image = "ghcr.io/8iops/merchant-portal@sha256:" + "a" * 64
    portal = {"name": "portal", "securityContext": {"runAsUser": 65532}, "volumeMounts": [], "env": []}
    pod = {"nodeSelector": {"kubernetes.io/hostname": "r640"}, "containers": [portal], "volumes": [],
           "serviceAccountName": "merchant-portal", "automountServiceAccountToken": False}
    labels = {"app": "merchant-portal", "resource_ref": "ecd636e33a475cb508d2b81cd09446e8"}
    deployment = {"apiVersion": "apps/v1", "kind": "Deployment",
                  "metadata": {"name": "merchant-portal", "namespace": "re8ch-merchant"},
                  "spec": {"replicas": 1, "strategy": {"type": "Recreate"},
                           "template": {"metadata": {"labels": labels}, "spec": pod}}}
    updated = render(deployment, image)
    assert not pod["volumes"] and render(updated, image) == updated
    target = updated["spec"]["template"]["spec"]
    assert target["containers"][0]["volumeMounts"][0]["readOnly"]
    assert target["volumes"][0]["projected"]["sources"][0]["serviceAccountToken"]["expirationSeconds"] == 600
    with pytest.raises(ValueError):
        render(deployment, "latest")
    pod["serviceAccountName"] = "default"
    with pytest.raises(ValueError):
        render(deployment, image)
    pod["serviceAccountName"] = "merchant-portal"
    pod["containers"].append(portal)
    with pytest.raises(ValueError):
        render(deployment, image)
