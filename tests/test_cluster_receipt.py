import copy
import json
import sys
from pathlib import Path

import pytest
from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/releases"))
from cluster_receipt import ReceiptRejected, materialize, recover
from unified_bundle import validate_schema


DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
BINDING = "c" * 64
OPERATION = "11111111-2222-4333-8444-555555555555"
UID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def accepted_configmap(sequence=3):
    state = {
        "schemaVersion": "delivery.re8ch.com/accepted-state/v1alpha1",
        "releaseId": "demo", "clusterRef": "re8ch-atlantic", "clusterBindingDigest": BINDING,
        "lastOperationId": OPERATION, "requestDigest": DIGEST_A,
        "bundleReference": "oci://ghcr.io/re8ch/demo", "payloadDigest": DIGEST_B,
        "appliedDigest": DIGEST_A, "inventoryDigest": DIGEST_B, "inventory": [], "objectRefs": [],
        "sequence": sequence, "updatedAt": "2026-11-30T01:02:03Z", "blocked": False,
    }
    result = {
        "apiVersion": "delivery.re8ch.com/release-result/v1alpha1", "operationId": OPERATION,
        "releaseId": "demo", "requestDigest": DIGEST_A, "approvedDigest": DIGEST_A,
        "observedDigest": DIGEST_A, "inventoryDigest": DIGEST_B,
        "startedAt": "2026-11-30T01:01:00Z", "finishedAt": "2026-11-30T01:02:00Z",
        "outcome": "healthy", "health": {"status": "healthy"},
    }
    return {
        "metadata": {"namespace": "demo", "name": "ssa-state-demo", "uid": UID,
                     "resourceVersion": str(40 + sequence),
                     "labels": {"delivery.re8ch.com/accepted-state": "true"}},
        "data": {"accepted-state.json": json.dumps(state), "last-result.json": json.dumps(result)},
    }


def test_receipt_is_canonical_target_bound_and_contains_no_raw_inventory():
    cm = accepted_configmap()
    first = materialize(cm, "re8ch-atlantic", BINDING)
    reordered = copy.deepcopy(cm)
    reordered["data"]["accepted-state.json"] = json.dumps(
        json.loads(reordered["data"]["accepted-state.json"]), sort_keys=True)
    second = materialize(reordered, "re8ch-atlantic", BINDING)
    assert first == second
    assert first["receiptId"] == "sha256:0c3a13cfaf5a96bca2e150c6e7677ec055e279c5e60394791f2944b0331311ab"
    assert "inventory" not in first["artifact"]
    assert "objectRefs" not in json.dumps(first)


@pytest.mark.parametrize("cluster,binding", [
    ("wrong-cluster", BINDING),
    ("re8ch-atlantic", "d" * 64),
])
def test_wrong_authenticated_cluster_or_binding_digest_is_rejected(cluster, binding):
    with pytest.raises(ReceiptRejected, match="authenticated cluster"):
        materialize(accepted_configmap(), cluster, binding)


def test_discovery_requires_exact_label_and_matching_result_digest():
    cm = accepted_configmap()
    cm["metadata"]["labels"] = {}
    with pytest.raises(ReceiptRejected, match="discovery label"):
        materialize(cm, "re8ch-atlantic", BINDING)
    cm = accepted_configmap()
    result = json.loads(cm["data"]["last-result.json"])
    result["inventoryDigest"] = DIGEST_A
    cm["data"]["last-result.json"] = json.dumps(result)
    with pytest.raises(ReceiptRejected, match="digests disagree"):
        materialize(cm, "re8ch-atlantic", BINDING)


def test_relist_recovery_replays_pending_in_sequence_and_deduplicates():
    newer = accepted_configmap(sequence=4)
    older = accepted_configmap(sequence=2)
    pending = recover([newer, older, copy.deepcopy(older)], "re8ch-atlantic", BINDING)
    assert [item["release"]["sequence"] for item in pending] == [2, 4]
    replay = recover([newer, older], "re8ch-atlantic", BINDING,
                     acknowledged={pending[0]["receiptId"]})
    assert [item["release"]["sequence"] for item in replay] == [4]


def test_changed_source_version_produces_a_new_idempotency_key():
    first = materialize(accepted_configmap(), "re8ch-atlantic", BINDING)
    cm = accepted_configmap()
    cm["metadata"]["resourceVersion"] = "99"
    second = materialize(cm, "re8ch-atlantic", BINDING)
    assert first["receiptId"] != second["receiptId"]


def test_acknowledgement_is_narrow_and_cannot_carry_a_cluster_command():
    ack = {"apiVersion": "delivery.re8ch.com/cluster-receipt-ack/v1alpha1",
           "receiptId": "sha256:" + "e" * 64, "disposition": "accepted",
           "acceptedAt": "2026-11-30T01:04:00Z", "cloudSequence": 9}
    validate_schema(ack, "cluster-receipt-ack.schema.json")
    ack["command"] = {"patch": {"kind": "Deployment"}}
    with pytest.raises(ValidationError, match="Additional properties"):
        validate_schema(ack, "cluster-receipt-ack.schema.json")
