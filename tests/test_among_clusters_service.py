from pathlib import Path
import yaml


ROOT = Path(__file__).resolve().parents[1]
IMAGE_DIGEST = "sha256:36065d8d2335e0a447d24a0b07562c859b54cee1cfb1e824e536addfe2d6557a"
CHART_DIGEST = "sha256:43c9c89801afe04bbb97b89933606a086da34d5e9bb6507d1b89ef4653fc541b"
AGENT_CHART_DIGEST = "sha256:e546d8e9056a85b813488524282727a6135a0cc544f39d2dc5a8afe23bb042a3"


def _native_objects():
    return [
        item
        for item in yaml.safe_load_all(
            (ROOT / "platform/among-clusters/native-release.yaml").read_text()
        )
        if item
    ]


def _object(objects, kind, name):
    return next(
        item
        for item in objects
        if item["kind"] == kind and item["metadata"]["name"] == name
    )


def test_cloud_ssa_consumes_digest_locked_native_release():
    objects = _native_objects()
    assert not (ROOT / "platform/among-clusters/release.yaml").exists()
    assert all("toolkit.fluxcd.io" not in item["apiVersion"] for item in objects)

    deployments = {
        name: _object(objects, "Deployment", name)
        for name in (
            "among-clusters-hub",
            "among-clusters-agent",
            "among-clusters-gateway",
            "among-clusters-credential-broker",
        )
    }
    for deployment in deployments.values():
        image = deployment["spec"]["template"]["spec"]["containers"][0]["image"]
        assert image == f"ghcr.io/re8ch/among-clusters@{IMAGE_DIGEST}"

    hub_source = (
        "oci://ghcr.io/re8ch/charts/among-clusters-hub@" + CHART_DIGEST
    )
    agent_source = (
        "oci://ghcr.io/re8ch/charts/among-clusters-agent@" + AGENT_CHART_DIGEST
    )
    assert deployments["among-clusters-hub"]["metadata"]["annotations"][
        "delivery.re8ch.com/rendered-from"
    ] == hub_source
    assert deployments["among-clusters-agent"]["metadata"]["annotations"][
        "delivery.re8ch.com/rendered-from"
    ] == agent_source

    gateway_spec = deployments["among-clusters-gateway"]["spec"]["template"]["spec"]
    assert gateway_spec["nodeSelector"] == {"kubernetes.io/hostname": "r640"}
    assert gateway_spec["tolerations"] == [{
        "key": "node-role.kubernetes.io/control-plane",
        "operator": "Equal",
        "value": "true",
        "effect": "NoSchedule",
    }]
    agent_policy = _object(objects, "NetworkPolicy", "among-clusters-agent")
    assert agent_policy["spec"]["policyTypes"] == ["Ingress"]
    assert "egress" not in agent_policy["spec"]


def test_gitops_keeps_human_relay_separate_from_service_health():
    release = (ROOT / "platform/among-clusters/native-release.yaml").read_text()
    assert IMAGE_DIGEST in release
    assert CHART_DIGEST in release
    assert "controlled-cluster-relay" not in release
    assert "among-clusters-hub-agent" not in release
    headlamp_resources = (ROOT / "platform/headlamp/kustomization.yaml").read_text()
    assert "among-clusters-catalog.yaml" not in headlamp_resources
    assert not (ROOT / "platform/headlamp/among-clusters-catalog.yaml").exists()


def test_native_release_has_no_hidden_helm_lifecycle():
    objects = _native_objects()
    assert not any(item["kind"] in {"HelmRelease", "OCIRepository"} for item in objects)
    assert all(
        item["metadata"].get("annotations", {}).get(
            "delivery.re8ch.com/rendered-chart-version"
        ) == "0.3.25"
        for item in objects
    )


def test_legacy_contracts_are_retained_for_review_but_not_reapplied():
    objects = list(yaml.safe_load_all((ROOT / "platform/among-clusters/contracts.yaml").read_text()))
    assert any(item["kind"] == "CollaborationCluster" for item in objects)
    kustomization = yaml.safe_load((ROOT / "platform/among-clusters/kustomization.yaml").read_text())
    assert "contracts.yaml" not in kustomization["resources"]


def test_legacy_agent_cleanup_is_name_scoped():
    objects = list(yaml.safe_load_all((ROOT / "platform/among-clusters/legacy-agent-cleanup.yaml").read_text()))
    role = next(item for item in objects if item["kind"] == "Role")
    job = next(item for item in objects if item["kind"] == "Job")
    assert role["rules"][0] == {
        "apiGroups": ["helm.toolkit.fluxcd.io"],
        "resources": ["helmreleases"],
        "resourceNames": ["among-clusters-hub-agent"],
        "verbs": ["get", "delete"],
    }
    assert role["rules"][1] == {
        "apiGroups": ["batch"],
        "resources": ["jobs"],
        "resourceNames": ["among-clusters-legacy-agent-cleanup"],
        "verbs": ["delete"],
    }
    assert "among-clusters-hub-agent" in job["spec"]["template"]["spec"]["containers"][0]["args"][0]


def test_byoc_pilot_enables_generation_bound_managed_access_grants():
    objects = list(yaml.safe_load_all((ROOT / "platform/among-clusters/byoc-pilot.yaml").read_text()))
    by_kind = {}
    for item in objects:
        by_kind.setdefault(item["kind"], {})[item["metadata"]["name"]] = item
    for cluster in ("qwen", "artc"):
        peer = by_kind["Peer"][f"re8ch-{cluster}"]
        assert peer["spec"]["localIdentityRef"] == "re8ch"
        policy = by_kind["PeerPolicy"][f"{cluster}-kubernetes-api"]
        assert policy["spec"]["protocols"] == ["kubernetes-api"]
        grant = by_kind["ManagedAccessGrant"][f"{cluster}-headlamp-admin"]
        assert grant["spec"]["peerRef"] == f"re8ch-{cluster}"
        assert grant["spec"]["advertisementRef"] == f"{cluster}-default-kubernetes"
        assert grant["spec"]["scope"] == "Cluster"
        assert grant["spec"]["approved"] is True


def test_cloud_platform_reads_only_the_reviewed_atlantic_authority_objects():
    objects = list(yaml.safe_load_all((ROOT / "platform/among-clusters/byoc-pilot.yaml").read_text()))
    role = next(item for item in objects if item["kind"] == "Role")
    binding = next(item for item in objects if item["kind"] == "RoleBinding")

    assert role["metadata"] == {
        "name": "re8ch-cloud-platform-atlantic-broker",
        "namespace": "byoc-pilot",
        "annotations": {
            "peering.re8ch.com/reviewed-grant-uid": "38dfc3fb-3792-4dae-87e9-6be9bad42f2c",
        },
        "labels": {
            "app.kubernetes.io/part-of": "among-clusters",
            "delivery.re8ch.com/authority": "github-cloud-ssa",
        },
    }
    assert role["rules"] == [
        {"apiGroups": ["peering.re8ch.com"], "resources": ["managedaccessgrants"],
         "resourceNames": ["re8ch-atlantic-cloud-admin"], "verbs": ["get", "use"]},
        {"apiGroups": ["peering.re8ch.com"], "resources": ["serviceadvertisements"],
         "resourceNames": ["re8ch-atlantic-default-kubernetes"], "verbs": ["get"]},
        {"apiGroups": ["peering.re8ch.com"], "resources": ["importedservices"],
         "resourceNames": ["re8ch-atlantic-default-kubernetes-re8ch-atlantic"], "verbs": ["get"]},
        {"apiGroups": ["peering.re8ch.com"], "resources": ["peers"],
         "resourceNames": ["re8ch-atlantic"], "verbs": ["get"]},
        {"apiGroups": ["peering.re8ch.com"], "resources": ["clusteridentities"],
         "resourceNames": ["re8ch"], "verbs": ["get"]},
    ]
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "Role",
        "name": "re8ch-cloud-platform-atlantic-broker",
    }
    assert binding["subjects"] == [{
        "kind": "ServiceAccount",
        "name": "re8ch-cloud-platform",
        "namespace": "ai-operations",
    }]


def test_byoc_pilot_is_provider_star_and_exports_mihomos_explicitly():
    objects = list(yaml.safe_load_all((ROOT / "platform/among-clusters/byoc-pilot.yaml").read_text()))
    names = {(item["kind"], item["metadata"]["name"]) for item in objects}
    assert ("Peer", "qwen-artc") not in names
    assert ("AuthenticatedLink", "qwen-artc") not in names
    assert ("PeerPolicy", "qwen-artc-default-deny") not in names

    policy = next(item for item in objects if item["kind"] == "PeerPolicy" and item["metadata"]["name"] == "re8ch-mihomos-egress")
    assert policy["spec"] == {
        "peerSelector": {"matchAllReady": True},
        "serviceClasses": ["network.egress.mihomo"],
        "protocols": ["tcp"],
        "ports": [17891],
        "directions": ["export"],
        "maxAdvertisements": 1,
    }

    pilot = list(yaml.safe_load_all((ROOT / "platform/among-clusters/mihomos-pilot.yaml").read_text()))
    service = next(item for item in pilot if item["kind"] == "Service")
    assert service["kind"] == "Service"
    assert service["metadata"]["namespace"] == "egress-fabric"
    assert service["metadata"]["labels"]["peering.re8ch.com/advertise"] == "true"
    assert service["metadata"]["annotations"]["peering.re8ch.com/target-peers"] == "*"
    assert service["spec"]["internalTrafficPolicy"] == "Local"
    assert service["spec"]["clusterIP"] == "10.43.252.214"
    assert service["spec"]["ports"][0]["port"] == 17891

    policy = next(item for item in pilot if item["kind"] == "NetworkPolicy")
    assert policy["metadata"]["name"] == "among-clusters-gateway-mihomos-egress"
    assert policy["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "among-clusters-gateway"
    rule = policy["spec"]["egress"][0]
    assert rule["to"][0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "egress-fabric"
    assert rule["to"][0]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "mihomos-node-cn"

    cilium_policy = next(item for item in pilot if item["kind"] == "CiliumNetworkPolicy")
    assert cilium_policy["spec"]["endpointSelector"]["matchLabels"] == {
        "app.kubernetes.io/name": "among-clusters-gateway"
    }
    assert cilium_policy["spec"]["egress"] == [{
        "toEntities": ["host", "remote-node"],
        "toPorts": [{"ports": [{"port": "17891", "protocol": "TCP"}]}],
    }]
    assert rule["to"][1]["ipBlock"]["cidr"] == "10.181.22.128/32"
    assert rule["to"][2]["ipBlock"]["cidr"] == "10.43.252.214/32"
    assert rule["ports"] == [{"protocol": "TCP", "port": 17891}]
    assert policy["metadata"]["annotations"]["re8ch.com/network-authority"] == "public-mesh/inventory.json#r640.publicAuthority"
    assert policy["metadata"]["annotations"]["re8ch.com/r640-dummy-purpose"] == "internal-host-endpoint-only-not-public"
