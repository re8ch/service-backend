from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "operations/releases/platform-root-seed/agent-custody-route-access.yaml"


def objects():
    return [item for item in yaml.safe_load_all(SEED.read_text()) if item]


def test_seed_is_only_separate_namespaced_role_and_binding():
    items = objects()
    assert len(items) == 2
    assert {(x["apiVersion"], x["kind"], x["metadata"]["namespace"], x["metadata"]["name"])
            for x in items} == {
        ("rbac.authorization.k8s.io/v1", "Role", "tenant-infrastructure", "agent-custody-route-release"),
        ("rbac.authorization.k8s.io/v1", "RoleBinding", "tenant-infrastructure", "agent-custody-route-release"),
    }
    assert not any(x["kind"] in {"HTTPRoute", "Secret", "ClusterRole", "ClusterRoleBinding"} for x in items)


def test_route_ssa_permissions_are_exact_and_non_creating():
    role = next(x for x in objects() if x["kind"] == "Role")
    assert role["rules"] == [{
        "apiGroups": ["gateway.networking.k8s.io"],
        "resources": ["httproutes"],
        "resourceNames": ["agent-session-custody"],
        "verbs": ["get", "patch"],
    }]
    # GET binds pre-existing UID; PATCH is SSA. No create/delete/list/update,
    # wildcard route, Secret, namespace-wide or RBAC write admission is granted.
    for rule in role["rules"]:
        assert set(rule["verbs"]).isdisjoint({"create", "delete", "list", "watch", "update", "bind", "escalate"})
        assert all("*" not in rule[key] for key in ("apiGroups", "resources", "resourceNames", "verbs"))


def test_binding_uses_existing_agent_runtime_delivery_group_only():
    binding = next(x for x in objects() if x["kind"] == "RoleBinding")
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "agent-custody-route-release",
    }
    assert binding["subjects"] == [{
        "apiGroup": "rbac.authorization.k8s.io", "kind": "Group", "name": "re8ch:release-executor:agent-runtime",
    }]
