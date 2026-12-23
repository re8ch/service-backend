"""Metadata-only bootstrap contract for #5717. No deployment or credential input."""

import json
import subprocess
import sys
from pathlib import Path

import yaml


AUTHORITY = Path(__file__).resolve().parents[3] / "delivery/authority.yaml"
REPOSITORY = "biziops/identity-gitops"
ENVIRONMENT = "release-executor-identity-access"
ENDPOINT = f"repos/{REPOSITORY}/environments/{ENVIRONMENT}"
WRITER = "bounded-cloud-ssa"

# Each target key has one dedicated GitHub Environment Secret, SIREN_<key>.
# No credential material or arbitrary target declarations enter this profile.
TARGETS = {
    "payments/siren-stripe-live": (
        "STRIPE_RESTRICTED_KEY", "STRIPE_SIGNING_SECRET", "USAGE_STRIPE_SIGNING_SECRET",
    ),
    "payments/siren-paypal-live": (
        "PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_APP_ID",
        "PAYPAL_MERCHANT", "PAYPAL_WEBHOOK_ID", "USAGE_PAYPAL_WEBHOOK_ID",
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


def main():
    if len(sys.argv) != 1:
        return 2
    try:
        result = inspect()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, yaml.YAMLError):
        result = {"error": "metadata_unavailable"}
    # Existing release profiles cannot carry Secret material. A separate
    # reviewed platform capability is required even when all names exist.
    print(json.dumps({"state": "blocked", "reason": "approved-secret-injection-required", **result}))
    return 1


if __name__ == "__main__":
    sys.exit(main())
