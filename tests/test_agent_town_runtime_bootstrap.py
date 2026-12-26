import subprocess
import sys
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "operations/releases/platform-root-seed/agent-town-runtime-bootstrap.yaml"
PINNED_AI_IMAGE = "registry.re8ch.com/image/re8ch-ai-operations@sha256:77cff2d86573d72b80051bc6aa46105f8763a99868e204a2a56a938517476625"
sys.path.insert(0, str(ROOT / "operations/releases"))
from unified_bundle import canonical, digest


def documents(path: Path) -> list[dict]:
    return [item for item in yaml.safe_load_all(path.read_text()) if item]


def identity(item: dict) -> str:
    group = item["apiVersion"].split("/", 1)[0] if "/" in item["apiVersion"] else "core"
    namespace = item["metadata"].get("namespace", "_")
    return f'{group}/{item["kind"]}/{namespace}/{item["metadata"]["name"]}'


RUNTIME_IDENTITIES = {
    "apps/Deployment/tenant-infrastructure/agent-federation-controller",
    "networking.k8s.io/NetworkPolicy/tenant-infrastructure/agent-federation-controller",
    "core/Service/tenant-infrastructure/agent-federation-controller",
    "core/ServiceAccount/tenant-infrastructure/agent-federation-controller",
    "gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/agent-federation-github-webhook",
    "apps/Deployment/tenant-infrastructure/agent-town-supervisor",
    "networking.k8s.io/NetworkPolicy/tenant-infrastructure/agent-town-supervisor",
}

SEED_IDENTITIES = RUNTIME_IDENTITIES | {
    "core/ConfigMap/tenant-infrastructure/ssa-state-observability-chart-birfucate-metering-age-1a62fa481a",
    "rbac.authorization.k8s.io/Role/tenant-infrastructure/observability-chart-birfucate-metering-agent-federation",
    "rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/observability-chart-birfucate-metering-agent-federation",
    "core/ConfigMap/tenant-infrastructure/ssa-state-observability-chart-birfucate-metering-age-3384c4dc1f",
    "rbac.authorization.k8s.io/Role/tenant-infrastructure/observability-chart-birfucate-metering-agent-town-supervisor",
    "rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/observability-chart-birfucate-metering-agent-town-supervisor",
    "rbac.authorization.k8s.io/Role/mitos-trial/agent-federation-controller",
    "rbac.authorization.k8s.io/RoleBinding/mitos-trial/agent-federation-controller",
    "rbac.authorization.k8s.io/Role/opensandbox-system/agent-federation-controller",
    "rbac.authorization.k8s.io/RoleBinding/opensandbox-system/agent-federation-controller",
}


def test_seed_has_exact_inventory_and_no_secret_payloads():
    items = documents(SEED)
    inventory = sorted(identity(item) for item in items)
    assert set(inventory) == SEED_IDENTITIES
    assert digest(canonical(inventory)) == "sha256:89154fdcb00562da2f30eb1d72650c923de08566c416091d3d4d2c2081084fc2"
    assert all(item["kind"] != "Secret" for item in items)


def test_seed_runtime_matches_the_production_chart_render(tmp_path):
    resources = documents(ROOT / "clusters/re8ch/domains/observability-metering/resources.yaml")
    release = next(item for item in resources if item.get("kind") == "HelmRelease"
                   and item["metadata"]["name"] == "birfucate-metering")
    values = tmp_path / "values.yaml"
    release["spec"]["values"]["tenantPlatform"]["image"] = PINNED_AI_IMAGE
    release["spec"]["values"]["tenantPlatform"]["provider"]["image"] = PINNED_AI_IMAGE
    values.write_text(yaml.safe_dump(release["spec"]["values"], sort_keys=False))
    rendered = subprocess.check_output([
        "helm", "template", "birfucate-metering",
        str(ROOT / "clusters/re8ch/charts/birfucate-metering"),
        "--namespace", "observability-ai", "--kube-version", "1.35.0",
        "--include-crds", "-f", str(values),
    ], text=True)
    chart_items = [item for item in yaml.safe_load_all(rendered) if item]
    expected = {identity(item): item for item in chart_items if identity(item) in RUNTIME_IDENTITIES}
    seeded = {identity(item): item for item in documents(SEED) if identity(item) in RUNTIME_IDENTITIES}
    assert expected.keys() == RUNTIME_IDENTITIES
    assert seeded == expected


def test_standard_network_policies_keep_controller_egress_bounded():
    items = documents(SEED)
    policies = {item["metadata"]["name"]: item for item in items if item["kind"] == "NetworkPolicy"}
    controller = policies["agent-federation-controller"]
    supervisor = policies["agent-town-supervisor"]
    assert controller["apiVersion"] == supervisor["apiVersion"] == "networking.k8s.io/v1"
    assert controller["spec"]["policyTypes"] == ["Ingress", "Egress"]
    assert supervisor["spec"]["policyTypes"] == ["Egress"]
    controller_cidrs = {
        target["ipBlock"]["cidr"]
        for rule in controller["spec"]["egress"]
        for target in rule["to"] if "ipBlock" in target
    }
    assert controller_cidrs == {"10.43.0.1/32", "10.43.0.10/32"}
    assert "0.0.0.0/0" not in SEED.read_text()
    deployment = next(item for item in items if item["kind"] == "Deployment"
                      and item["metadata"]["name"] == "agent-federation-controller")
    environment = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
    env = {item["name"]: item.get("value") for item in environment}
    assert env["HTTP_PROXY"] == env["HTTPS_PROXY"] == (
        "http://identity-egress-gitops-headless.egress-fabric.svc.cluster.local:17893"
    )
    assert env["AGENT_FEDERATION_DISPATCH_CONCURRENCY"] == "8"
    collaboration_secret = next(item for item in environment
                                if item["name"] == "GITHUB_COLLABORATION_WEBHOOK_SECRET")
    assert collaboration_secret["valueFrom"]["secretKeyRef"] == {
        "name": "agent-federation-collaboration-webhook", "key": "secret", "optional": True,
    }
    route = next(item for item in items if item["kind"] == "HTTPRoute"
                 and item["metadata"]["name"] == "agent-federation-github-webhook")
    paths = [rule["matches"][0]["path"]["value"] for rule in route["spec"]["rules"]]
    assert paths == ["/hooks/agent-federation/github", "/hooks/agent-federation/github-app"]
    proxy_rule = next(
        rule for rule in controller["spec"]["egress"]
        if rule.get("ports") == [{"port": 17893, "protocol": "TCP"}]
    )
    assert proxy_rule["to"] == [{
        "namespaceSelector": {"matchLabels": {
            "kubernetes.io/metadata.name": "egress-fabric",
        }},
        "podSelector": {"matchLabels": {
            "app.kubernetes.io/name": "identity-egress",
        }},
    }]


def test_observability_executor_has_exact_cilium_policy_authority():
    items = documents(SEED)
    role = next(item for item in items if item["kind"] == "Role"
                and item["metadata"]["namespace"] == "tenant-infrastructure"
                and item["metadata"]["name"] ==
                "observability-chart-birfucate-metering-agent-federation")
    rule = next(rule for rule in role["rules"] if rule["apiGroups"] == ["cilium.io"])
    assert rule == {
        "apiGroups": ["cilium.io"],
        "resources": ["ciliumnetworkpolicies"],
        "resourceNames": ["agent-federation-controller"],
        "verbs": ["get", "patch", "update"],
    }


def test_runtime_rbac_is_namespaced_and_minimal():
    items = documents(SEED)
    roles = {(item["metadata"]["namespace"], item["metadata"]["name"]): item
             for item in items if item["kind"] == "Role"}
    assert roles[("mitos-trial", "agent-federation-controller")]["rules"] == [{
        "apiGroups": ["mitos.run"], "resources": ["sandboxes"], "verbs": ["get", "create"],
    }]
    assert roles[("opensandbox-system", "agent-federation-controller")]["rules"] == [{
        "apiGroups": ["sandbox.opensandbox.io"], "resources": ["batchsandboxes"],
        "verbs": ["get", "create"],
    }]
    federation_rules = roles[(
        "tenant-infrastructure", "observability-chart-birfucate-metering-agent-federation",
    )]["rules"]
    supervisor_rules = roles[(
        "tenant-infrastructure", "observability-chart-birfucate-metering-agent-town-supervisor",
    )]["rules"]
    network_rules = [rule for rule in federation_rules + supervisor_rules
                     if rule["apiGroups"] == ["networking.k8s.io"]]
    assert network_rules == [{
        "apiGroups": ["networking.k8s.io"], "resources": ["networkpolicies"],
        "resourceNames": ["agent-federation-controller"], "verbs": ["get", "patch", "update"],
    }, {
        "apiGroups": ["networking.k8s.io"], "resources": ["networkpolicies"],
        "resourceNames": ["agent-town-supervisor"], "verbs": ["get", "patch", "update"],
    }]
    serialized = SEED.read_text()
    assert "ClusterRole" not in serialized
    assert "delete" not in serialized
    assert serialized.count("cilium.io") == 1
