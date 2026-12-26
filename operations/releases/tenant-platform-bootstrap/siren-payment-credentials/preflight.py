"""Metadata-only bootstrap contract for #5717. No deployment or credential input."""

import json
import re
import subprocess
import sys
from pathlib import Path

import yaml


AUTHORITY = Path(__file__).resolve().parents[3] / "delivery/authority.yaml"
REPOSITORY = "biziops/identity-gitops"
ENVIRONMENT = "release-executor-identity-access"
ENDPOINT = f"repos/{REPOSITORY}/environments/{ENVIRONMENT}"
WRITER = "bounded-cloud-ssa"
ACCOUNT = "siren-payment-credential-writer"
CLUSTERS = AUTHORITY.parents[2] / "platform/cloud-platform/cluster-bindings.json"
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, yaml.YAMLError)

# Each target key has one dedicated GitHub Environment Secret, SIREN_<key>.
# No credential material or arbitrary target declarations enter this profile.
TARGETS = {
    "payments/siren-stripe-live": (
        "STRIPE_RESTRICTED_KEY", "STRIPE_SIGNING_SECRET", "USAGE_STRIPE_SIGNING_SECRET",
    ),
    "payments/siren-paypal-live": (
        "PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET",
    ),
}


def metadata(path, query):
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "--method", "GET",
         ENDPOINT + path, "--jq", query],
        check=True, capture_output=True, text=True, timeout=20,
    )
    return json.loads(result.stdout)


def inspect():
    spec = yaml.safe_load(AUTHORITY.read_text())["spec"]
    domain = spec["domains"]["identity-access"]
    if (spec["writer"], domain["repository"], domain["ref"], domain["environment"]) != (
        WRITER, "https://github.com/" + REPOSITORY, "refs/heads/main", ENVIRONMENT,
    ):
        return {"error": "authority_mismatch"}
    protected = metadata("", '.name == "' + ENVIRONMENT + '" and '
                         '.deployment_branch_policy.custom_branch_policies == true and '
                         'any(.protection_rules[]; .type == "branch_policy")')
    if protected is not True or metadata(
        "/deployment-branch-policies",
        '.total_count == 1 and (.branch_policies | length) == 1 and '
        '.branch_policies[0].type == "branch" and .branch_policies[0].name == "main"',
    ) is not True:
        return {"error": "main_only_environment_required"}
    # The Actions metadata API returns names and timestamps only. Reject
    # incomplete pages rather than incorrectly asserting missing credentials.
    names = metadata("/secrets?per_page=100",
                     "if .total_count == (.secrets | length) then [.secrets[].name] else null end")
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return {"error": "incomplete_metadata"}
    return {"missing": {
        target: ["SIREN_" + key for key in keys if "SIREN_" + key not in names]
        for target, keys in TARGETS.items()
    }}


def observe(namespace, resource, name, fields):
    # Limit kubectl output to the fields used below. Never query Secret objects.
    return subprocess.run(
        ["kubectl", "get", resource, name, "-n", namespace, "--ignore-not-found",
         "--request-timeout=10s", "-o", "jsonpath=" + fields],
        check=True, capture_output=True, text=True, timeout=15,
    ).stdout.rstrip("\r\n")


def receipt(stage):
    release = "platform-root-initial-siren-payment-" + stage
    name = "ssa-state-" + release
    raw = observe("payments", "configmap", name,
                  r'{.metadata.uid}{"\u001e"}'
                  r'{.data.accepted-state\.json}{"\u001e"}{.data.last-result\.json}')
    if not raw:
        return "absent"
    uid, accepted, last = raw.split("\x1e")
    if not uid:
        return "unknown"
    if not accepted or not last:
        return "incomplete"
    state, result = json.loads(accepted), json.loads(last)
    expected = {f"core/ConfigMap/payments/{name}"}
    if stage == "targets":
        expected.update("core/Secret/" + target for target in TARGETS)
    else:
        expected.update(f"admissionregistration.k8s.io/{kind}/_/{ACCOUNT}"
                        for kind in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding"))
        expected.add(f"rbac.authorization.k8s.io/Role/payments/{ACCOUNT}")
    digest = state["acceptedDigest"]
    if (state["schemaVersion"] != "delivery.re8ch.com/accepted-state/v1alpha1"
            or state["clusterRef"] != "re8ch" or state["blocked"] is not False
            or state["releaseId"] != release or result["releaseId"] != release
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            or state["appliedDigest"] != digest or result["observedDigest"] != digest
            or not state["lastOperationId"] or state["lastOperationId"] != result["operationId"]
            or result["outcome"] not in ("applied", "healthy")
            or result["application"]["status"] != "complete"
            or sorted(state["inventory"]) != sorted(expected)):
        return "mismatch"
    return "recorded"


def consumer_references():
    lines = observe("payments", "deployment", "nuclio-payment-registry-api",
                    r'{range .spec.template.spec.containers[?(@.name=="payment-registry-api")].env[*]}'
                    r'{.name}{" "}{.valueFrom.secretKeyRef.name}{" "}{.valueFrom.secretKeyRef.key}{"\n"}{end}')
    if not lines:
        return "absent"
    expected = {f"SOFTWARE_{key} {target.split('/')[1]} {key}"
                for target, keys in TARGETS.items() for key in keys}
    names = {line.split()[0] for line in expected}
    matches = [line for line in lines.splitlines() if line.partition(" ")[0] in names]
    return "referenced" if sorted(matches) == sorted(expected) else "mismatch"


def cluster_stages():
    stages = dict.fromkeys(("cluster", "guard_receipt", "target_receipt",
                            "writer_identity", "consumer_references"), "unknown")
    try:
        uid = json.loads(CLUSTERS.read_text())["clusters"]["re8ch"]["apiServiceRef"]["uid"]
        live = observe("default", "service", "kubernetes", "{.metadata.uid}")
        if not uid or live != uid:
            stages["cluster"] = "mismatch"
            return stages
    except ERRORS:
        return stages
    stages["cluster"] = "matched"
    for stage, probe in (
        ("guard_receipt", lambda: receipt("guard")),
        ("target_receipt", lambda: receipt("targets")),
        ("writer_identity", lambda: "present" if observe(
            "siren-payment-executor", "serviceaccount", ACCOUNT, "{.metadata.uid}") else "absent"),
        ("consumer_references", consumer_references),
    ):
        try:
            stages[stage] = probe()
        except ERRORS:
            # Unavailable evidence for one stage must not hide the other observations.
            continue
    return stages


def main():
    if len(sys.argv) != 1:
        return 2
    try:
        result = inspect()
    except ERRORS:
        result = {"error": "metadata_unavailable"}
    stages = {"source_names": "unknown", "signed_delivery": "unverified",
              "consumer_use": "unverified"}
    if "error" in result:
        reason = result["error"]
    else:
        stages["source_names"] = "missing" if any(result["missing"].values()) else "listed"
        stages.update(cluster_stages())
        reason = next((key + "_" + status for key, status in stages.items()
                       if status in ("missing", "unknown", "absent", "incomplete", "mismatch")),
                      "signed_delivery_unverified")
    # This is diagnostic evidence only. Keep the activation gate closed.
    state = "metadata_observed" if reason == "signed_delivery_unverified" else "incomplete"
    print(json.dumps({"state": state, "reason": reason, "stages": stages, **result}))
    return 1


if __name__ == "__main__":
    sys.exit(main())
