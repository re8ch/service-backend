import datetime as dt
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/gitops-intent"))
from cloud_operations import Coordinator, Store, trusted_plan_request  # noqa: E402


NOW = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)

def DIGEST(char):
    return "sha256:" + char * 64
RENDERED = b"""apiVersion: v1
kind: ConfigMap
metadata: {name: api-conformance-runner-projection-contract, namespace: api-conformance-runners}
data: {authority: flux-system-policy-boundary}
"""


class Dispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, repository, workflow, inputs):
        self.calls.append((repository, workflow, inputs))
        return str(len(self.calls))

    def status(self, _repository, _run_id):
        return {"phase": "queued"}


def receipt(executor_id, sequence, artifact="a", binding="b" * 64, outcome="healthy"):
    return {
        "apiVersion": "delivery.re8ch.com/cluster-receipt/v1alpha1",
        "receiptId": DIGEST(str(sequence)),
        "cluster": {"ref": "re8ch", "bindingDigest": binding},
        "release": {
            "id": "api-conformance-runner-projection",
            "sequence": sequence,
            "operationId": executor_id,
        },
        "result": {
            "outcome": outcome,
            "health": {"status": "healthy" if outcome == "healthy" else "degraded"},
            "startedAt": NOW.isoformat(),
            "finishedAt": NOW.isoformat(),
        },
        "artifact": {
            "bundleReference": "oci://ghcr.io/re8ch/service-backend-release/api-conformance-runner-projection",
            "requestDigest": DIGEST("f"),
            "payloadDigest": DIGEST("e"),
            "appliedDigest": DIGEST(artifact),
            "observedDigest": DIGEST(artifact),
            "inventoryDigest": DIGEST("d"),
        },
        "source": {
            "namespace": "api-conformance-runners",
            "name": "ssa-state",
            str("uid"): str(uuid.uuid4()),
            "resourceVersion": str(sequence),
        },
        "observedAt": NOW.isoformat(),
    }


def setup_history(tmp_path, *, candidate_binding="b" * 64, candidate_outcome="healthy"):
    dispatcher = Dispatcher()
    store = Store(tmp_path / "cloud.sqlite")
    cloud = Coordinator(store, dispatcher, now=lambda: NOW, rollback_key=b"k" * 32)
    plan = cloud.register_plan(
        trusted_plan_request(
            "api-conformance-runner", "sandbox", "re8ch/service-backend", "a" * 40
        ),
        rendered=RENDERED,
    )
    operations = []
    for index in (1, 2):
        operation = cloud.apply(
            {
                "apiVersion": "delivery.re8ch.com/gitops-apply-request/v1alpha1",
                "planId": plan["planId"],
                "planDigest": plan["planDigest"],
                "idempotencyKey": f"apply-key-{index}",
            },
            rendered=RENDERED,
        )
        executor_id = str(uuid.uuid4())
        store.bind_executor_operation(operation["operationId"], executor_id)
        item = receipt(
            executor_id,
            index,
            artifact="a" if index == 1 else "c",
            binding=candidate_binding if index == 1 else "b" * 64,
            outcome=candidate_outcome if index == 1 else "healthy",
        )
        store.put_receipt(
            item,
            {
                "status": "passed",
                "probe": "tenant-mcp/service_instance_list",
                "observedAt": NOW.isoformat(),
            },
        )
        operations.append((store.operation(operation["operationId"]), item))
    return cloud, dispatcher, operations


def rollback_request(source, candidate):
    return {
        "apiVersion": "delivery.re8ch.com/gitops-rollback-request/v1alpha1",
        "sourceOperationId": source["operationId"],
        "receiptId": candidate["receiptId"],
        "approvalRef": "issue://3622/approved",
        "idempotencyKey": "rollback-key-1",
    }


def test_rollback_dispatches_history_bound_authorization(tmp_path):
    cloud, dispatcher, history = setup_history(tmp_path)
    candidate_operation, candidate = history[0]
    source_operation, _ = history[1]
    result = cloud.rollback(rollback_request(source_operation, candidate))
    assert result["action"] == "rollback"
    assert result["sourceOperationId"] == source_operation["operationId"]
    assert result["requestedDigest"] == candidate["artifact"]["appliedDigest"]
    inputs = dispatcher.calls[-1][2]
    assert "rollback_authorization" in inputs and "rollback_digest" not in inputs
    import json

    authorization = json.loads(inputs["rollback_authorization"])
    assert authorization["receiptId"] == candidate["receiptId"]
    assert authorization["sourceSequence"] == 2
    assert authorization["clusterRef"] == "re8ch"
    assert authorization["signature"].startswith("hmac-sha256:")
    assert cloud.rollback(rollback_request(source_operation, candidate)) == result


@pytest.mark.parametrize(
    "binding,outcome,match",
    [
        ("c" * 64, "healthy", "cluster, or binding"),
        ("b" * 64, "degraded", "not healthy"),
    ],
)
def test_rollback_rejects_cross_binding_or_unhealthy_history(
    tmp_path, binding, outcome, match
):
    cloud, dispatcher, history = setup_history(
        tmp_path, candidate_binding=binding, candidate_outcome=outcome
    )
    with pytest.raises(ValueError, match=match):
        cloud.rollback(rollback_request(history[1][0], history[0][1]))
    assert len(dispatcher.calls) == 2


def test_rollback_rejects_unknown_and_stale_source(tmp_path):
    cloud, dispatcher, history = setup_history(tmp_path)
    request = rollback_request(history[1][0], history[0][1])
    with pytest.raises(ValueError, match="unknown"):
        cloud.rollback({**request, "receiptId": DIGEST("9")})
    with pytest.raises(ValueError, match="stale"):
        cloud.rollback({**request, "sourceOperationId": history[0][0]["operationId"]})
    assert len(dispatcher.calls) == 2
