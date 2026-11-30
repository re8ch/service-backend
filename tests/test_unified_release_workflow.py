from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_unified_release_publishes_and_verifies_exact_oci_digest():
    workflow = (ROOT / ".github/workflows/unified-release.yml").read_text()
    assert "workflow_dispatch:" in workflow
    assert "gitops artifact push" in workflow
    assert "flux push artifact" not in workflow
    assert 'oci_digest="$(jq -r .digest' in workflow
    assert "cosign sign --yes \"$immutable\"" in workflow
    assert "unified-release.yml@refs/heads/main" in workflow
    assert "payloadDigest" in workflow
    assert "ghcr.io/re8ch/service-backend-release" in workflow
    assert "EXECUTOR_AUDIENCE" in workflow
    assert "operation_materialize.py hydrate" in workflow
    assert "ssa_executor.py" in workflow
    assert "get secrets -n api-conformance-runners" in workflow
    assert "rollback_drill" in workflow
    assert "rollback-drill-invalid" in workflow


def test_explicit_rollback_consumes_only_cloud_signed_accepted_history():
    workflow = (ROOT / ".github/workflows/unified-release.yml").read_text()
    assert "rollback_authorization" in workflow
    assert "GITOPS_ROLLBACK_AUTHORIZATION_KEY" in workflow
    assert "rollback_authorization.py" in workflow
    assert "operation_args=(--action rollback --approval-ref" in workflow
    assert 'executor_args=(--current-bundle "$RUNNER_TEMP/current/release.bundle" --rollback-stage runtime)' in workflow
    assert 'gitops artifact pull "${reference}@${oci_digest}"' in workflow


def test_canary_contract_is_exactly_namespaced_and_non_pruning():
    contract = yaml.safe_load((ROOT / "contracts/releases/api-conformance-runner-projection.yaml").read_text())
    assert contract["spec"]["target"]["namespace"] == "api-conformance-runners"
    assert contract["spec"]["authorization"]["resources"] == ["core/ConfigMap"]
    assert contract["spec"]["authorization"]["objectNames"] == ["api-conformance-runner-projection-contract"]
    assert contract["spec"]["lifecycle"]["prune"] is False
    assert contract["spec"]["lifecycle"]["healthChecks"][0]["jsonPointer"] == "/data/authority"
