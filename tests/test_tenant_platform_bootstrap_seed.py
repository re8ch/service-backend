import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/releases"))
from operations.releases import main_domain_profile, ssa_executor, unified_bundle


ADMISSION_ID = "main-tenant-runtime-platform-bootstrap-admission"
ACCESS_ID = "tenant-platform-bootstrap-seed-access"
ADMISSION_SOURCE = ROOT / "operations/releases/platform-bootstrap-seed-release" / ADMISSION_ID
ACCESS_SOURCE = ROOT / "operations/releases/tenant-platform-bootstrap/seed-access"
ROOT_SEED = ROOT / "operations/releases/platform-root-seed/tenant-platform-bootstrap-access.yaml"


def docs(path: Path) -> list[dict]:
    return [item for item in yaml.safe_load_all(path.read_text()) if item]


def identity(item: dict) -> tuple[str, str | None, str]:
    metadata = item["metadata"]
    return item["kind"], metadata.get("namespace"), metadata["name"]


def cel_literal(value) -> str:
    if isinstance(value, dict):
        return "{" + ",".join(f"'{key}':{cel_literal(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(cel_literal(item) for item in value) + "]"
    return repr(value)


def test_release_projection_matches_authoritative_seed():
    authoritative = docs(ROOT / "operations/releases/tenant-platform-bootstrap-access.yaml")
    expected = [
        item
        for item in authoritative
        if identity(item)
        in {
            ("ValidatingAdmissionPolicy", None, "github-tenant-platform-bootstrap"),
            ("ValidatingAdmissionPolicyBinding", None, "github-tenant-platform-bootstrap"),
            ("Role", "tenant-infrastructure", "github-tenant-platform-bootstrap"),
            ("RoleBinding", "tenant-infrastructure", "github-tenant-platform-bootstrap"),
        }
    ]
    projected = docs(ADMISSION_SOURCE / "resources.yaml") + docs(ACCESS_SOURCE / "resources.yaml")
    assert projected == expected


def test_admission_allows_only_the_exact_seed_access_rbac_shape():
    items = docs(ROOT / "operations/releases/tenant-platform-bootstrap-access.yaml")
    policy = next(item for item in items if item["kind"] == "ValidatingAdmissionPolicy")
    role = next(item for item in items if identity(item) ==
                ("Role", "tenant-infrastructure", "github-tenant-platform-bootstrap"))
    binding = next(item for item in items if identity(item) ==
                   ("RoleBinding", "tenant-infrastructure", "github-tenant-platform-bootstrap"))
    validations = ["".join(item["expression"].split())
                   for item in policy["spec"]["validations"]]

    assert (
        "(object.kindin['Role','RoleBinding']&&"
        "object.metadata.namespace=='tenant-infrastructure'&&"
        "object.metadata.name=='github-tenant-platform-bootstrap')"
    ) in validations[0]
    assert (
        "(object.metadata.namespace=='tenant-infrastructure'&&"
        "object.metadata.name=='github-tenant-platform-bootstrap'&&"
        f"object.roleRef=={cel_literal(binding['roleRef'])}&&"
        f"object.subjects=={cel_literal(binding['subjects'])})"
    ) in validations[3]
    assert (
        "(object.metadata.namespace=='tenant-infrastructure'&&"
        "object.metadata.name=='github-tenant-platform-bootstrap'&&"
        f"object.rules=={cel_literal(role['rules'])})"
    ) in validations[4]


def test_root_prerequisite_is_exact_and_non_mutating_outside_seed():
    items = docs(ROOT_SEED)
    assert {identity(item) for item in items} == {
        ("ConfigMap", "tenant-infrastructure", f"ssa-state-{ADMISSION_ID}"),
        ("Role", "tenant-infrastructure", ADMISSION_ID),
        ("RoleBinding", "tenant-infrastructure", ADMISSION_ID),
        ("ClusterRole", None, ADMISSION_ID),
        ("ClusterRoleBinding", None, ADMISSION_ID),
        ("Role", "tenant-infrastructure", "github-tenant-platform-bootstrap-seed-access"),
        ("RoleBinding", "tenant-infrastructure", "github-tenant-platform-bootstrap-seed-access"),
        ("Role", "toolhive-system", "github-tenant-platform-bootstrap-toolhive-access"),
        ("RoleBinding", "toolhive-system", "github-tenant-platform-bootstrap-toolhive-access"),
        ("Role", "re8ch-default", "github-tenant-platform-bootstrap-mailbox-adoption-access"),
        ("RoleBinding", "re8ch-default", "github-tenant-platform-bootstrap-mailbox-adoption-access"),
    }
    roles = {(item["kind"], item["metadata"]["name"]): item
             for item in items if item["kind"] in {"Role", "ClusterRole"}}
    assert roles[("Role", ADMISSION_ID)]["rules"] == [
        {"apiGroups": [""], "resources": ["configmaps"],
         "resourceNames": [f"ssa-state-{ADMISSION_ID}"],
         "verbs": ["get", "patch", "update"]},
    ]
    assert roles[("Role", "github-tenant-platform-bootstrap-seed-access")]["rules"] == [
        {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["roles"],
         "resourceNames": ["github-tenant-platform-bootstrap"],
         "verbs": ["get", "patch", "update", "escalate", "bind"]},
        {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["rolebindings"],
         "resourceNames": ["github-tenant-platform-bootstrap"],
         "verbs": ["get", "patch", "update"]},
    ]
    assert roles[("Role", "github-tenant-platform-bootstrap-toolhive-access")]["rules"] == [
        {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["roles"],
         "resourceNames": ["agent-runtime-domain-toolhive-system"],
         "verbs": ["get", "patch", "update", "escalate", "bind"]},
    ]
    assert roles[("Role", "github-tenant-platform-bootstrap-mailbox-adoption-access")]["rules"] == [
        {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["roles"],
         "resourceNames": ["tenant-api-mailbox-adoption-read"],
         "verbs": ["get", "patch", "update", "escalate", "bind"]},
        {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["roles"],
         "verbs": ["create"]},
        {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["rolebindings"],
         "resourceNames": ["tenant-api-mailbox-adoption-read"],
         "verbs": ["get", "patch", "update"]},
        {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["rolebindings"],
         "verbs": ["create"]},
    ]
    cluster_role = next(item for item in items if item["kind"] == "ClusterRole")
    assert cluster_role["rules"] == [{
        "apiGroups": ["admissionregistration.k8s.io"],
        "resources": ["validatingadmissionpolicies", "validatingadmissionpolicybindings"],
        "resourceNames": ["github-tenant-platform-bootstrap"],
        "verbs": ["get", "patch", "update"],
    }]
    serialized = ROOT_SEED.read_text()
    for forbidden in ("secrets", "deployments", "delete", "'*'", '"*"'):
        assert forbidden not in serialized
    assert serialized.count("verbs: [create]") == 2


def test_signed_release_contracts_compile_exact_inventory():
    releases = (
        (ADMISSION_ID, ADMISSION_SOURCE, ROOT / "contracts/releases/main-domain" / f"{ADMISSION_ID}.yaml", [
            "admissionregistration.k8s.io/ValidatingAdmissionPolicy/_/github-tenant-platform-bootstrap",
            "admissionregistration.k8s.io/ValidatingAdmissionPolicyBinding/_/github-tenant-platform-bootstrap",
        ]),
        (ACCESS_ID, ACCESS_SOURCE, ROOT / "contracts/releases/bootstrap" / f"{ACCESS_ID}.yaml", [
            "rbac.authorization.k8s.io/Role/tenant-infrastructure/github-tenant-platform-bootstrap",
            "rbac.authorization.k8s.io/RoleBinding/tenant-infrastructure/github-tenant-platform-bootstrap",
        ]),
    )
    for release_id, source, contract_path, inventory in releases:
        rendered = subprocess.run(
            ["kubectl", "kustomize", str(source)], check=True, capture_output=True
        ).stdout
        contract = yaml.safe_load(contract_path.read_text())
        archive, manifest = unified_bundle.compile_bundle(contract, rendered)
        assert archive
        assert manifest["releaseId"] == release_id
        assert manifest["inventory"] == inventory
    profile = main_domain_profile.validate_contract(
        (ROOT / "contracts/releases/main-domain" / f"{ADMISSION_ID}.yaml").relative_to(ROOT)
    )
    assert profile["release-id"] == ADMISSION_ID
    assert profile["kubernetes-group"] == "re8ch:release-executor:tenant-runtime"


def test_admission_takeover_is_exact_and_not_globally_protected():
    contract = yaml.safe_load(
        (ROOT / "contracts/releases/main-domain" / f"{ADMISSION_ID}.yaml").read_text()
    )
    assert contract["spec"]["authorization"]["forceConflictObjects"] == [
        "admissionregistration.k8s.io/ValidatingAdmissionPolicy/_/github-tenant-platform-bootstrap",
        "admissionregistration.k8s.io/ValidatingAdmissionPolicyBinding/_/github-tenant-platform-bootstrap",
    ]
    assert {"ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"}.isdisjoint(
        ssa_executor.PROTECTED_KINDS
    )


def test_workflow_fails_closed_before_seed_apply():
    main_workflow = (ROOT / ".github/workflows/main-domain-release.yml").read_text()
    assert f'if [[ "$RELEASE_ID" == {ADMISSION_ID} ]]' in main_workflow
    for check in (
        "patch validatingadmissionpolicy/github-tenant-platform-bootstrap",
        "patch validatingadmissionpolicybinding/github-tenant-platform-bootstrap",
        "create validatingadmissionpolicies.admissionregistration.k8s.io",
        "delete validatingadmissionpolicy/github-tenant-platform-bootstrap",
    ):
        assert check in main_workflow
    bootstrap_workflow = (ROOT / ".github/workflows/tenant-platform-bootstrap.yml").read_text()
    assert "seed-access|tenant-plugin-route|pg-re8ch-exact-access" in bootstrap_workflow
    seed_preflight = bootstrap_workflow.split(
        "if [[ '${{ inputs.target }}' == seed-access ]]", 1
    )[1].split("elif [[ '${{ inputs.target }}' == toolhive-domain-access ]]", 1)[0]
    assert 'can-i create roles -n "$ns"' not in seed_preflight
    assert 'can-i create rolebindings -n "$ns"' not in seed_preflight
    for check in (
        'patch role/github-tenant-platform-bootstrap -n "$ns"',
        'escalate role/github-tenant-platform-bootstrap -n "$ns"',
        'bind role/github-tenant-platform-bootstrap -n "$ns"',
        'delete role/github-tenant-platform-bootstrap -n "$ns"',
    ):
        assert check in bootstrap_workflow
