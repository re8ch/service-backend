import re
from pathlib import Path

import yaml


def test_receipt_writer_has_only_isolated_cas_access():
    root = Path(__file__).resolve().parents[1]
    source = root / "operations/releases/platform-root-seed/agent-receipts.yaml"
    role, binding = yaml.safe_load_all(source.read_text())
    namespace, policy, guard = yaml.safe_load_all(
        source.with_name("agent-receipts-namespace.yaml").read_text()
    )
    target = "re8ch-agent-receipts"
    assert namespace["kind"] == "Namespace"
    assert namespace["metadata"] == {
        "name": target,
        "labels": {"pod-security.kubernetes.io/enforce": "restricted"},
    }
    group = "rbac.authorization.k8s.io"
    for item, kind in ((role, "Role"), (binding, "RoleBinding")):
        assert item["apiVersion"] == group + "/v1"
        assert item["kind"] == kind
        assert item["metadata"] == {"name": "session-custody-receipts", "namespace": target}
    assert role["rules"] == [{
        "apiGroups": [""], "resources": ["configmaps"], "verbs": ["get", "create", "update"]
    }]
    assert binding["roleRef"] == {
        "apiGroup": group, "kind": "Role", "name": role["metadata"]["name"]
    }
    assert binding["subjects"] == [{
        "kind": "ServiceAccount", "name": "session-custody", "namespace": "tenant-infrastructure"
    }]
    assert policy["kind"] == "ValidatingAdmissionPolicy"
    assert guard["kind"] == "ValidatingAdmissionPolicyBinding"
    assert guard["spec"] == {"policyName": policy["metadata"]["name"], "validationActions": ["Deny"]}
    spec = policy["spec"]
    assert spec["failurePolicy"] == "Fail"
    assert spec["matchConstraints"] == {"resourceRules": [{
        "apiGroups": [""], "apiVersions": ["v1"], "operations": ["CREATE", "UPDATE"],
        "resources": ["configmaps"], "scope": "Namespaced",
    }]}
    assert spec["matchConditions"] == [{
        "name": "receipt-writer",
        "expression": f"request.namespace == '{target}' && request.userInfo.username == "
                      "'system:serviceaccount:tenant-infrastructure:session-custody'",
    }]
    expression = spec["validations"][0]["expression"]
    pattern = expression.removeprefix("object.metadata.name.matches('").removesuffix("')")
    assert pattern.startswith("^") and pattern.endswith("$")
    receipt = "agent-session-12345678-90ab-cdef-1234-567890abcdef"
    assert re.fullmatch(pattern, receipt)
    for name in ("ssa-state-platform-root", "kube-root-ca.crt", receipt + "-other", "agent-session-foo"):
        assert not re.fullmatch(pattern, name)
