import copy
import json
import sys
from pathlib import Path

import pytest
import yaml
from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/releases"))
from cluster_receipt import ReceiptRejected, materialize, outbox_entries, outbox_key, recover
from receipt_delivery import CloudIntake, DurableQueue, Gone, IntakeRejected, ReceiptAgent
import operation_materialize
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


def test_outbox_entries_are_exact_target_bound_and_operation_keyed():
    cm = accepted_configmap()
    receipt = materialize(cm, "re8ch-atlantic", BINDING)
    cm["data"][outbox_key(OPERATION)] = json.dumps(receipt)
    assert outbox_entries(cm, "re8ch-atlantic", BINDING) == [receipt]
    cm["data"]["receipt-outbox.wrong.json"] = json.dumps(receipt)
    with pytest.raises(ReceiptRejected, match="outbox key"):
        outbox_entries(cm, "re8ch-atlantic", BINDING)


def test_durable_queue_replays_until_narrow_ack(tmp_path):
    receipt = materialize(accepted_configmap(), "re8ch-atlantic", BINDING)
    queue = DurableQueue(tmp_path / "queue")
    queue.enqueue(receipt)
    queue.enqueue(receipt)
    assert queue.pending() == [receipt]
    ack = {"apiVersion": "delivery.re8ch.com/cluster-receipt-ack/v1alpha1",
           "receiptId": receipt["receiptId"], "disposition": "accepted",
           "acceptedAt": "2026-11-30T01:04:00Z", "cloudSequence": 1}
    queue.acknowledge(ack)
    assert queue.pending() == []


def test_cloud_intake_is_idempotent_identity_bound_and_monotonic(tmp_path):
    receipt = materialize(accepted_configmap(), "re8ch-atlantic", BINDING)
    intake = CloudIntake(tmp_path / "intake.sqlite", {
        "system:serviceaccount:gitops-events:receipt-agent": {
            "clusterRef": "re8ch-atlantic", "bindingDigest": BINDING}})
    identity = {"subject": "system:serviceaccount:gitops-events:receipt-agent",
                "audience": "https://receipts.tools.re8ch.com/v1/intake"}
    assert intake.accept(receipt, identity)["disposition"] == "accepted"
    assert intake.accept(receipt, identity)["disposition"] == "duplicate"
    with pytest.raises(IntakeRejected, match="unregistered"):
        intake.accept(receipt, {**identity, "subject": "another-agent"})


def test_agent_relists_after_gone_and_replays_offline_queue(tmp_path):
    cm = accepted_configmap()
    receipt = materialize(cm, "re8ch-atlantic", BINDING)
    cm["data"][outbox_key(OPERATION)] = json.dumps(receipt)
    sent = []
    def sender(value):
        sent.append(value["receiptId"])
        return {"apiVersion": "delivery.re8ch.com/cluster-receipt-ack/v1alpha1",
                "receiptId": value["receiptId"], "disposition": "accepted",
                "acceptedAt": "2026-11-30T01:04:00Z", "cloudSequence": len(sent)}
    agent = ReceiptAgent("re8ch-atlantic", BINDING, DurableQueue(tmp_path / "queue"), sender)
    lists = iter([([cm], "40"), ([cm], "41")])
    watches = iter([Gone(), []])
    def watch(_):
        outcome = next(watches)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    assert agent.recover(lambda: next(lists), watch) == "41"
    assert sent == [receipt["receiptId"], receipt["receiptId"]]


def test_state_patch_appends_outbox_entry_and_refuses_rewrite(tmp_path):
    cm = accepted_configmap(sequence=2)
    old_state = json.loads(cm["data"]["accepted-state.json"])
    old_result = json.loads(cm["data"]["last-result.json"])
    new_operation = "22222222-3333-4444-8555-666666666666"
    state = {**old_state, "lastOperationId": new_operation, "sequence": 3,
             "updatedAt": "2026-11-30T01:05:00Z"}
    result = {**old_result, "operationId": new_operation,
              "finishedAt": "2026-11-30T01:05:00Z"}
    root = tmp_path / "state"
    (root / "state").mkdir(parents=True)
    (root / "state/demo.json").write_text(json.dumps(state))
    cm_path = tmp_path / "cm.json"
    cm_path.write_text(json.dumps(cm))
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(result))
    output = tmp_path / "patch.json"
    operation_materialize.state_patch(cm_path, root, "demo", result_path, output)
    patch = json.loads(output.read_text())
    key = outbox_key(new_operation)
    assert key in patch["data"]
    receipt = json.loads(patch["data"][key])
    assert receipt["release"]["operationId"] == new_operation
    tampered = copy.deepcopy(cm)
    tampered["data"][key] = json.dumps({"tampered": True})
    cm_path.write_text(json.dumps(tampered))
    with pytest.raises(ValueError, match="immutable receipt"):
        operation_materialize.state_patch(cm_path, root, "demo", result_path, output)


def test_receipt_agent_manifest_is_outbound_read_only_and_short_lived():
    documents = []
    for relative in ("operations/releases/platform-root-seed/cluster-receipt-access.yaml",
                     "clusters/re8ch/components/gitops-receipts/resources.yaml"):
        documents.extend(item for item in yaml.safe_load_all((ROOT / relative).read_text()) if item)
    by_identity = {(item["kind"], item["metadata"]["namespace"], item["metadata"]["name"]): item
                   for item in documents if item["metadata"].get("namespace")}
    role = by_identity[("Role", "observability-system", "cloud-ssa-receipt-reader")]
    assert role["rules"] == [{"apiGroups": [""], "resources": ["configmaps"],
                               "verbs": ["get", "list", "watch"]}]
    deployment = by_identity[("Deployment", "gitops-events", "receipt-agent")]
    pod = deployment["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    token = pod["volumes"][2]["projected"]["sources"][0]["serviceAccountToken"]
    assert token == {"path": "receipts/token", "audience": "https://receipts.tools.re8ch.com/v1/intake",
                     "expirationSeconds": 600}
    source = (ROOT / "clusters/re8ch/components/gitops-receipts/receipt_agent.py").read_text()
    assert "kubectl" not in source and "PATCH" not in source and "DELETE" not in source
    assert not any(env["name"].startswith("GITHUB") for env in
                   deployment["spec"]["template"]["spec"]["containers"][0]["env"])


def test_receipt_intake_has_only_tokenreview_authority_and_persistent_cas():
    documents = [item for item in yaml.safe_load_all(
        (ROOT / "operations/releases/platform-root-seed/cluster-receipt-access.yaml").read_text()) if item]
    cluster_role = next(item for item in documents
                        if item["kind"] == "ClusterRole" and item["metadata"]["name"] == "cloud-receipt-token-reviewer")
    assert cluster_role["rules"] == [{"apiGroups": ["authentication.k8s.io"],
                                       "resources": ["tokenreviews"], "verbs": ["create"]}]
    intake = (ROOT / "clusters/re8ch/components/gitops-receipts/receipt_intake.py").read_text()
    assert "INSERT OR IGNORE INTO identity" in intake
    assert "isolation_level=\"IMMEDIATE\"" in intake
    assert "PATCH" not in intake and "DELETE" not in intake


@pytest.mark.parametrize("domain", list(yaml.safe_load(
    (ROOT / "operations/delivery/authority.yaml").read_text())["spec"]["domains"]))
def test_postcheck_release_scope(domain):
    from dataclasses import replace
    from datetime import datetime, timedelta
    from operations.delivery.postcheck import Scope, Observation, assess

    receipt = materialize(accepted_configmap(), "re8ch-atlantic", BINDING)
    scope = Scope(domain, receipt["receiptId"], "demo", "a"*40, "stage", "read", "run-1")
    now = datetime.fromisoformat("2026-11-30T01:03:00+00:00")
    probes = [Observation(scope, k, now, True) for k in ("runtime", "consumer", "cleanup")]
    telemetry = [Observation(scope, k, now, True) for k in ("sentry", "posthog")]

    def check(items, when=now, source=receipt):
        return assess(source, scope, items, now=when, window=timedelta(minutes=5))

    assert check(telemetry)["functional"] == "pending"
    assert check(probes[:-1] + telemetry)["functional"] == "pending"
    assert check(probes)["functional"] == "verified"
    assert not check(probes)["sentryDeployRecorded"]
    retry = assess(receipt, replace(scope, run="run-2"), [], now=now, window=timedelta(minutes=5))
    assert retry["deploymentKey"] == check(probes)["deploymentKey"]
    assert retry["functional"] == "pending"
    for outcome, health, expected in [("applied", "unknown", "pending"),
                                      ("rolled-back", "healthy", "failed"),
                                      ("healthy", "degraded", "failed")]:
        config = accepted_configmap()
        result = json.loads(config["data"]["last-result.json"])
        result.update(outcome=outcome, health={"status": health})
        config["data"]["last-result.json"] = json.dumps(result)
        changed = materialize(config, "re8ch-atlantic", BINDING)
        target = replace(scope, receipt_id=changed["receiptId"])
        report = assess(changed, target, [replace(p, scope=target) for p in probes],
                        now=now, window=timedelta(minutes=5))
        assert report["functional"] == expected
    assert check(probes + telemetry)["posthogAnnotationRecorded"]
    assert check(probes + [replace(telemetry[0], passed=False)])["functional"] == "verified"
    assert check(probes, now + timedelta(minutes=6))["functional"] == "pending"
    for probe in probes:
        assert check([replace(probe, passed=False)] + probes)["functional"] == "failed"
    for field in vars(scope):
        with pytest.raises(ValueError, match="unrelated"):
            check(probes + [replace(probes[0], scope=replace(scope, **{field: "other"}))])
    for delta in (-61, 1):
        with pytest.raises(ValueError, match="unrelated"):
            check([replace(probes[0], at=now + timedelta(seconds=delta))])
    with pytest.raises(ValueError, match="predates"):
        check(probes[:2] + [replace(probes[2], at=now - timedelta(seconds=1))])
    other = copy.deepcopy(receipt)
    other["cluster"]["ref"] = "other"
    with pytest.raises(ValueError, match="unexpected deployment"):
        check(probes, source=other)


def test_preferences_composition():
    from datetime import datetime, timedelta
    from operations.delivery.preferences import check_preferences

    config = accepted_configmap()
    for key, value in config["data"].items():
        data = json.loads(value)
        data["releaseId"] = "identity-access-domain-supabase-identity"
        if "clusterRef" in data:
            data["clusterRef"] = "re8ch"
        config["data"][key] = json.dumps(data)
    receipt = materialize(config, "re8ch", BINDING)
    status = dict(outcome="accepted", accepted_head="a"*40, pending=False,
                  fingerprint="b"*64, current_fingerprint="b"*64,
                  accepted_at="2026-11-30T01:02:45Z")
    now = datetime.fromisoformat("2026-11-30T01:03:00+00:00")
    marks = []

    def rows(scope, *kinds):
        return [dict(scope=scope, kind=k, passed=True, at=now.isoformat()) for k in kinds]

    args = dict(binding=BINDING, revision="a"*40, environment="stage",
                read_current=lambda: (receipt, dict(status)),
                hot=lambda s: rows(s, "consumer", "cleanup"),
                runtime=lambda s, r, read: rows(s, "runtime"),
                window=timedelta(minutes=5), clock=lambda: now,
                record=lambda r: marks.append(r) or {"sentryDeployRecorded": True})

    def check(**overrides):
        return check_preferences(**(args | overrides))

    first, retry = check(), check(record=None)
    assert first["functional"] == "verified" and first["sentryDeployRecorded"]
    assert first["deploymentKey"] == retry["deploymentKey"] and first["run"] != retry["run"]
    assert first["deployedAt"] == "2026-11-30T01:02:45+00:00"
    assert check(runtime=lambda *args: [])["functional"] == "pending"
    assert check(hot=lambda s: rows(s, "consumer"))["functional"] == "pending"
    with pytest.raises(ValueError, match="unrelated"):
        check(hot=lambda s: rows(s, "runtime"))
    with pytest.raises(ValueError, match="target"):
        check(binding="d"*64)
    with pytest.raises(ValueError, match="unconfirmed"):
        check(revision="f"*40)
    reads = iter([(receipt, status), (receipt, dict(status, pending=True))])
    with pytest.raises(ValueError, match="changed"):
        check(read_current=lambda: next(reads))
    def unavailable(report):
        raise OSError("unavailable journal")

    offline = check(record=unavailable)
    assert offline["functional"] == "verified" and not offline["sentryDeployRecorded"]
    status["accepted_at"] = None
    assert check()["deploymentKey"] is None
    assert len(marks) == 1
