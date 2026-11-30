from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "clusters/re8ch/components/release-compat"


def documents(name):
    return [item for item in yaml.safe_load_all((COMPONENT / name).read_text()) if item]


def test_retirement_identity_has_only_exact_instance_deletion():
    items = documents("retire-api-instances.yaml")
    role = next(item for item in items if item["kind"] == "Role")
    assert role["metadata"] == {"name": "release-compat-api-retirement", "namespace": "flux-system"}
    assert {tuple(rule["verbs"]) for rule in role["rules"]} == {("get", "delete")}
    assert all(rule.get("resourceNames") for rule in role["rules"])
    assert {rule["resources"][0] for rule in role["rules"]} == {"staticreleases", "releaseoperations"}


def test_job_deletes_exactly_the_role_allowlist():
    items = documents("retire-api-instances.yaml")
    role = next(item for item in items if item["kind"] == "Role")
    job = next(item for item in items if item["kind"] == "Job")
    args = job["spec"]["template"]["spec"]["containers"][0]["args"]
    allowed = {name for rule in role["rules"] for name in rule["resourceNames"]}
    targets = args[args.index("delete") + 1:args.index("--ignore-not-found=true")]
    assert allowed == {target.split("/", 1)[1] for target in targets}
    assert all(target.startswith(("staticrelease/", "releaseoperation/")) for target in targets)
    assert job["spec"]["template"]["spec"]["serviceAccountName"] == "release-compat-api-retirement"


def test_admission_allows_only_reviewed_retirement_identity():
    policy = next(
        item for item in documents("admission.yaml")
        if item["kind"] == "ValidatingAdmissionPolicy" and item["metadata"]["name"] == "delivery-immutable-operations"
    )
    expression = policy["spec"]["validations"][0]["expression"]
    assert expression.strip().endswith("'system:serviceaccount:flux-system:release-compat-api-retirement'")
    assert policy["spec"]["matchConstraints"]["resourceRules"][0]["operations"] == ["DELETE"]


def test_crds_remain_until_zero_instance_readback():
    resources = yaml.safe_load((COMPONENT / "kustomization.yaml").read_text())["resources"]
    assert resources.index("api.yaml") < resources.index("retire-api-instances.yaml")
    assert "admission.yaml" in resources
