from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_auth_gateway_runtime_contract_is_one_exact_deployment():
    contract = yaml.safe_load((ROOT / "contracts/releases/auth-gateway-runtime.yaml").read_text())
    spec = contract["spec"]
    assert spec["target"] == {"cluster": "re8ch", "namespace": "auth"}
    assert spec["authorization"] == {
        "fieldManager": "re8ch-release/auth-gateway-runtime",
        "resources": ["apps/Deployment"],
        "objectNames": ["re8ch-auth-gateway"],
        "allowClusterScoped": False,
    }
    assert spec["lifecycle"]["prune"] is False
    assert "Secret" in spec["lifecycle"]["protectedKinds"]
    assert spec["provenance"]["environment"] == "release-executor-auth-gateway"
    assert spec["provenance"]["audience"] == "https://kube-api.re8ch.com/release-executor-auth-gateway"


def test_auth_gateway_runtime_access_cannot_touch_mail_or_secrets():
    docs = list(yaml.safe_load_all((ROOT / "operations/releases/platform-root-seed/auth-gateway-runtime-access.yaml").read_text()))
    role = next(item for item in docs if item["kind"] == "Role")
    assert role["metadata"] == {"name": "auth-gateway-runtime-release", "namespace": "auth"}
    assert role["rules"] == [
        {"apiGroups": ["apps"], "resources": ["deployments"], "resourceNames": ["re8ch-auth-gateway"], "verbs": ["get", "patch", "update"]},
        {"apiGroups": [""], "resources": ["configmaps"], "resourceNames": ["ssa-state-auth-gateway-runtime"], "verbs": ["get", "patch", "update"]},
    ]
    binding = next(item for item in docs if item["kind"] == "RoleBinding")
    assert binding["subjects"] == [{"apiGroup": "rbac.authorization.k8s.io", "kind": "Group", "name": "re8ch:release-executor:auth-gateway"}]


def test_auth_gateway_runtime_workflow_proves_bounded_denials():
    workflow = (ROOT / ".github/workflows/auth-gateway-runtime-release.yml").read_text()
    for denied in (
        "get secrets -n auth",
        "patch service/re8ch-auth-gateway -n auth",
        "patch deployment/auth-postgrest -n auth",
        "delete deployment/re8ch-auth-gateway -n auth",
        "get pods/log -n auth",
        "create serviceaccounts/token -n auth",
        "impersonate users",
    ):
        assert denied in workflow
    assert "platform_kubernetes_resource_apply" not in workflow
    assert 'release=auth-gateway-runtime; deployment=re8ch-auth-gateway; container=gateway' in workflow
    assert 'auth_gateway_rollout_readback.py written' in workflow
    assert 'kubectl rollout status' not in workflow
