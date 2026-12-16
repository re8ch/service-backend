from pathlib import Path

import yaml


def test_receipt_writer_has_only_isolated_cas_access():
    root = Path(__file__).resolve().parents[1]
    source = root / "operations/releases/platform-root-seed/agent-receipts.yaml"
    namespace, role, binding = yaml.safe_load_all(source.read_text())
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
