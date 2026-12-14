import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from runtime import (  # noqa: E402
    AGENT_FEDERATION_COLLABORATION_WEBHOOK_CREDENTIAL_REF,
    AGENT_FEDERATION_WEBHOOK_CREDENTIAL_REF,
    CloudPlatform,
    Inventory,
    OperationError,
    OperationRunner,
)


def platform(executor):
    return CloudPlatform(Inventory([]), OperationRunner(executor), kubeconfig="test", ssh_config="test")


def test_agent_federation_projection_is_fixed_and_value_free():
    calls = []
    encoded = "c2VudGluZWw="

    def execute(argv, **kwargs):
        calls.append((argv, kwargs.get("input")))
        if "get" in argv and "-f" in argv:
            # The new target ownership preflight is distinct from broker source reads.
            metadata = json.loads(kwargs["input"])["metadata"]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"metadata": metadata}), "")
        if "get" in argv:
            payload = {
                "metadata": {"labels": {
                    "tenancy.re8ch.com/managed-by": "tenant-secret-broker",
                    "tenancy.re8ch.com/tenant": "re8ch",
                }},
                "data": {"secret": encoded},
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
        return subprocess.CompletedProcess(argv, 0, "secret/agent-federation-webhook\n", "")

    service = platform(execute)
    preview = service.project_agent_federation_webhook_credential(AGENT_FEDERATION_WEBHOOK_CREDENTIAL_REF)
    assert preview["target"] == "tenant-infrastructure/agent-federation-webhook"
    assert encoded not in json.dumps(preview)

    applied = service.project_agent_federation_webhook_credential(
        AGENT_FEDERATION_WEBHOOK_CREDENTIAL_REF, apply=True, plan_hash=preview["planHash"]
    )
    assert applied["applied"] is True
    manifest = json.loads(calls[-1][1])
    assert manifest["data"] == {"secret": encoded}
    assert encoded not in json.dumps(applied)


def test_agent_federation_projection_rejects_target_override_and_stale_plan():
    service = platform(lambda argv, **kwargs: subprocess.CompletedProcess(argv, 1, "", "missing"))
    for credential_ref, plan_hash in (("credential://other", ""), (AGENT_FEDERATION_WEBHOOK_CREDENTIAL_REF, "0" * 64)):
        try:
            service.project_agent_federation_webhook_credential(
                credential_ref, apply=True, plan_hash=plan_hash
            )
        except OperationError:
            pass
        else:
            raise AssertionError("unreviewed projection accepted")


def test_collaboration_webhook_projection_is_distinct_fixed_and_value_free():
    calls = []
    encoded = "Y29sbGFib3JhdGlvbg=="

    def execute(argv, **kwargs):
        calls.append((argv, kwargs.get("input")))
        if "get" in argv and "-f" in argv:
            # The new target ownership preflight is distinct from broker source reads.
            metadata = json.loads(kwargs["input"])["metadata"]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"metadata": metadata}), "")
        if "get" in argv:
            assert "agent-federation-collaboration-webhook-source" in argv
            payload = {
                "metadata": {"labels": {
                    "tenancy.re8ch.com/managed-by": "tenant-secret-broker",
                    "tenancy.re8ch.com/tenant": "re8ch",
                }},
                "data": {"secret": encoded},
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
        return subprocess.CompletedProcess(argv, 0, "secret/agent-federation-collaboration-webhook\n", "")

    service = platform(execute)
    preview = service.project_agent_federation_collaboration_webhook_credential(
        AGENT_FEDERATION_COLLABORATION_WEBHOOK_CREDENTIAL_REF
    )
    assert preview == {
        "applied": False,
        "planHash": preview["planHash"],
        "credentialRef": AGENT_FEDERATION_COLLABORATION_WEBHOOK_CREDENTIAL_REF,
        "source": "re8ch-default/agent-federation-collaboration-webhook-source",
        "target": "tenant-infrastructure/agent-federation-collaboration-webhook",
        "fieldManager": "re8ch-release/agent-federation-collaboration-webhook-credential",
    }
    assert encoded not in json.dumps(preview)

    applied = service.project_agent_federation_collaboration_webhook_credential(
        AGENT_FEDERATION_COLLABORATION_WEBHOOK_CREDENTIAL_REF,
        apply=True, plan_hash=preview["planHash"],
    )
    manifest = json.loads(calls[-1][1])
    assert manifest["metadata"]["name"] == "agent-federation-collaboration-webhook"
    assert manifest["metadata"]["annotations"]["credentials.re8ch.com/content-ref"] == (
        AGENT_FEDERATION_COLLABORATION_WEBHOOK_CREDENTIAL_REF
    )
    assert manifest["data"] == {"secret": encoded}
    assert encoded not in json.dumps(applied)


def test_webhook_projectors_reject_each_others_credential_reference():
    service = platform(lambda argv, **kwargs: subprocess.CompletedProcess(argv, 1, "", "missing"))
    calls = (
        (service.project_agent_federation_webhook_credential,
         AGENT_FEDERATION_COLLABORATION_WEBHOOK_CREDENTIAL_REF),
        (service.project_agent_federation_collaboration_webhook_credential,
         AGENT_FEDERATION_WEBHOOK_CREDENTIAL_REF),
    )
    for projector, credential_ref in calls:
        try:
            projector(credential_ref)
        except OperationError as error:
            assert error.code == "INVALID_CREDENTIAL_REFERENCE"
        else:
            raise AssertionError("cross-boundary credential reference accepted")
