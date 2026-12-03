from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def documents(path):
    return [item for item in yaml.safe_load_all(path.read_text()) if item]


def test_identity_egress_is_ha_digest_pinned_and_gates_google_discovery():
    docs = documents(ROOT / "clusters/re8ch/components/egress-fabric/identity-egress.yaml")
    deployment = next(item for item in docs if item["kind"] == "Deployment")
    service = next(item for item in docs if item["kind"] == "Service")
    budget = next(item for item in docs if item["kind"] == "PodDisruptionBudget")
    container = deployment["spec"]["template"]["spec"]["containers"][0]

    assert deployment["spec"]["replicas"] >= 2
    assert deployment["spec"]["strategy"]["rollingUpdate"] == {"maxSurge": 0, "maxUnavailable": 1}
    assert "@sha256:" in container["image"]
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert deployment["spec"]["template"]["spec"]["automountServiceAccountToken"] is False
    assert deployment["spec"]["template"]["spec"]["hostNetwork"] is False
    assert deployment["spec"]["template"]["spec"]["dnsPolicy"] == "ClusterFirst"
    init = deployment["spec"]["template"]["spec"]["initContainers"][0]
    assert init["env"][0]["name"] == "POD_IP"
    assert init["env"][0]["valueFrom"]["fieldRef"]["fieldPath"] == "status.podIP"
    assert init["env"][1]["name"] == "NODE_NAME"
    assert init["env"][1]["valueFrom"]["fieldRef"]["fieldPath"] == "spec.nodeName"
    assert "bind-address: ${POD_IP}" in init["args"][0]
    assert '"$NODE_NAME" = r640' in init["args"][0]
    assert container["args"][:2] == ["-d", "/var/lib/mihomo"]
    assert any(volume["name"] == "state" and "emptyDir" in volume for volume in deployment["spec"]["template"]["spec"]["volumes"])
    affinity = deployment["spec"]["template"]["spec"]["affinity"]
    preferred = affinity["podAntiAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"]
    assert preferred == [{
        "weight": 100,
        "podAffinityTerm": {
            "topologyKey": "kubernetes.io/hostname",
            "labelSelector": {"matchLabels": {"app.kubernetes.io/name": "identity-egress"}},
        },
    }]
    nodes = affinity["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"]
    assert nodes == ["overseas-kl", "overseas-la", "r640"]
    assert all("hostPort" not in port for port in container["ports"])
    assert "api.github.com" in container["readinessProbe"]["httpGet"]["path"]
    assert service["spec"]["internalTrafficPolicy"] == "Cluster"
    assert "clusterIP" not in service["spec"]
    assert "trafficDistribution" not in service["spec"]
    gitops_service = next(
        item for item in docs
        if item["kind"] == "Service" and item["metadata"]["name"] == "identity-egress-gitops")
    assert gitops_service["spec"]["internalTrafficPolicy"] == "Cluster"
    assert "clusterIP" not in gitops_service["spec"]
    assert "trafficDistribution" not in gitops_service["spec"]
    headless_service = next(
        item for item in docs
        if item["kind"] == "Service"
        and item["metadata"]["name"] == "identity-egress-gitops-headless")
    assert headless_service["spec"]["clusterIP"] == "None"
    assert headless_service["spec"]["selector"] == {
        "app.kubernetes.io/name": "identity-egress"}
    local_service = next(
        item for item in docs
        if item["kind"] == "Service" and item["metadata"]["name"] == "identity-egress-control-plane")
    assert local_service["spec"]["internalTrafficPolicy"] == "Local"
    assert local_service["spec"]["publishNotReadyAddresses"] is True
    assert "trafficDistribution" not in local_service["spec"]
    assert local_service["spec"]["clusterIP"] == "10.43.179.196"
    assert budget["spec"]["minAvailable"] == 1


def test_identity_egress_is_restricted_to_declared_identity_consumers():
    docs = documents(ROOT / "clusters/re8ch/components/egress-fabric/identity-egress.yaml")
    policy = next(item for item in docs if item["kind"] == "NetworkPolicy")
    rule = policy["spec"]["ingress"][0]
    dex_source, auth_source, flux_source, conformance_source = rule["from"]
    assert dex_source["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "dex"
    expression = dex_source["podSelector"]["matchExpressions"][0]
    assert expression == {
        "key": "app.kubernetes.io/name", "operator": "In", "values": ["dex", "dex-service"]}
    assert auth_source == {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": "auth"}},
        "podSelector": {
            "matchLabels": {"app.kubernetes.io/name": "re8ch-auth-gateway"}},
    }
    assert flux_source == {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": "flux-system"}},
        "podSelector": {
            "matchLabels": {"app": "source-controller"}},
    }
    assert conformance_source == {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": "api-conformance-system"}},
        "podSelector": {
            "matchLabels": {"app.kubernetes.io/name": "api-conformance-controller"}},
    }
    agent_town_policy = next(
        item for item in docs
        if item["kind"] == "NetworkPolicy"
        and item["metadata"]["name"] == "identity-egress-agent-town")
    agent_town_source = agent_town_policy["spec"]["ingress"][0]["from"][0]
    assert agent_town_source == {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": "tenant-infrastructure"}},
        "podSelector": {
            "matchLabels": {"app": "agent-federation-controller"}},
    }
    assert agent_town_policy["spec"]["ingress"][0]["ports"] == [
        {"port": 17893, "protocol": "TCP"}]


def test_identity_egress_is_reachable_from_the_cluster_root_overlay():
    domain = yaml.safe_load((ROOT / "clusters/re8ch/domains/networking/source/kustomization.yaml").read_text())
    assert "../../../components/egress-fabric/identity-egress.yaml" in domain["resources"]
