import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/releases"))
from job_evidence import EvidenceStore, log_tail

NOW = "2026-12-04T00:00:00+00:00"


@pytest.fixture
def evidence(tmp_path):
    store = EvidenceStore(tmp_path / "evidence.sqlite", {("re8ch", "tenant-a"): "a"}, now=lambda: NOW)
    operation = {"operationId": "op-1", "releaseId": "migration", "target": "re8ch/tenant-a",
                 "bundle": {"digest": "sha256:" + "a" * 64},
                 "github": {"repository": "org/repo", "workflow": ".github/workflows/release.yml", "commit": "a" * 40, "runId": "1"}}
    job = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"namespace": "tenant-a", "name": "migrate", "uid": "job-1"},
           "status": {"failed": 1, "conditions": [{"type": "Failed", "status": "True", "reason": "BackoffLimitExceeded", "message": "secret-value"}]}}
    key, = store.begin(operation, [job])
    return store, key, operation, job


def pod(uid="pod-1", reason="Error"):
    return {"kind": "Pod", "metadata": {"namespace": "tenant-a", "uid": uid,
            "ownerReferences": [{"kind": "Job", "uid": "job-1", "controller": True}]},
            "spec": {"nodeName": "private-node", "containers": [{"env": [{"value": "secret-value"}]}]},
            "status": {"podIP": "10.1.2.3", "containerStatuses": [{"name": "migration", "restartCount": 0,
                "imageID": "registry/private@sha256:" + "a" * 64,
                "state": {"terminated": {"reason": reason, "exitCode": 1,
                    "startedAt": "2026-12-04T00:00:00Z", "finishedAt": "2026-12-04T00:00:00.300Z", "message": "secret-value"}}}]}}


def read(store, key):
    return store.read(key, subject="operator-1", tenant=None, operator=True)


def test_subsecond_exit_and_deletion_retain_attempt_and_logs(evidence):
    store, key, _, job = evidence
    store.observe(key, "re8ch", "job-1", job)
    store.observe(key, "re8ch", "job-1", pod())
    store.ingest(key, "acknowledged", pod_uid="pod-1", raw='{"diagnosticCode":"migration-failed","sql":"sensitive row"}', stream_ref="stream-1")
    tombstone = pod()
    tombstone.pop("status")
    store.observe(key, "re8ch", "job-1", tombstone, deleted=True)
    store.observe(key, "re8ch", "job-1", job, deleted=True)
    # Reopen after both Kubernetes objects have gone; no cluster call is needed.
    body = read(EvidenceStore(store.database, now=lambda: NOW), key)
    attempt = body["attempts"]["pod-1"]
    assert attempt["deleted"] and attempt["attempt"] == 1
    assert attempt["containers"][0]["exitCode"] == 1
    assert attempt["containers"][0]["finishedAt"].endswith("00.300000+00:00")
    assert attempt["logs"]["tail"] == [{"diagnosticCode": "migration-failed"}]
    assert body["ingestion"]["state"] == "acknowledged"
    assert attempt["ingestion"]["streamRef"] == "stream-1"
    assert body["retryDecision"] == "exhausted"


def test_pre_admission_forbidden_is_distinct_from_image_failure(evidence):
    store, key, operation, job = evidence
    store.ssa(key, "admission", "rejected", "forbidden")
    rejected = read(store, key)
    assert rejected["jobUid"] is None and rejected["admissionCategory"] == "forbidden"
    assert rejected["runtime"] == "not-started" and rejected["ingestion"]["state"] == "failed"
    operation["operationId"] = "op-2"
    image_key, = store.begin(operation, [job])
    image_pod = pod()
    image_pod["status"]["containerStatuses"][0]["state"] = {"waiting": {"reason": "ImagePullBackOff", "message": "secret-value"}}
    store.observe(image_key, "re8ch", "job-1", image_pod)
    assert read(store, image_key)["attempts"]["pod-1"]["containers"][0]["reason"] == "ImagePullBackOff"


@pytest.mark.parametrize("mutation", ["cluster", "namespace", "owner", "uid"])
def test_runtime_binding_fails_closed(evidence, mutation):
    store, key, _, job = evidence
    store.observe(key, "re8ch", "job-1", job)
    obj, cluster, uid = pod(), "re8ch", "job-1"
    if mutation == "cluster": cluster = "other"
    if mutation == "namespace": obj["metadata"]["namespace"] = "tenant-b"
    if mutation == "owner": obj["metadata"]["ownerReferences"][0]["uid"] = "job-2"
    if mutation == "uid": uid = "job-2"
    with pytest.raises((PermissionError, ValueError)):
        store.observe(key, cluster, uid, obj)
    assert not read(store, key)["attempts"]


def test_redaction_suppresses_secret_token_sql_and_network_fields(evidence):
    store, key, _, job = evidence
    obj = pod()
    obj["status"]["containerStatuses"][0]["state"]["terminated"]["startedAt"] = "SQL row secret-value"
    store.observe(key, "re8ch", "job-1", obj)
    raw = 'password=secret-value\nBearer eyJ.token.signature\n10.1.2.3\nINSERT INTO users VALUES (\'private row\')\n{"diagnosticCode":"permission-denied","token":"secret-value"}'
    store.ingest(key, "failed", pod_uid="pod-1", raw=raw)
    encoded = json.dumps(read(store, key))
    for sentinel in ("secret-value", "eyJ.token", "10.1.2.3", "private row", "private-node", "registry/private"):
        assert sentinel not in encoded
    assert "permission-denied" in encoded
    assert log_tail("a" * 5000)["truncated"]
    assert log_tail('{"diagnosticCode":[]}')["suppressedLines"] == 1


def test_tenant_reads_and_denials_are_audited(evidence):
    store, key, _, _ = evidence
    for tenant in ("b", "", None):
        with pytest.raises(PermissionError):
            store.read(key, subject="tenant-reader", tenant=tenant)
    body = store.read(key, subject="tenant-reader", tenant="a")
    assert "workflow" not in body and "cluster" not in body
    with store.connect() as db:
        assert db.execute("SELECT allowed FROM audit ORDER BY rowid").fetchall() == [(0,), (0,), (0,), (1,)]


def test_unbound_namespace_is_operator_only(evidence):
    store, key, operation, job = evidence
    job["metadata"]["namespace"] = "unknown"
    other, = store.begin(operation, [job])
    with pytest.raises(PermissionError):
        store.read(other, subject="reader", tenant="unknown")
    assert read(store, other)["runtime"] == "pending"


def test_no_ack_without_stream_or_matching_pod(evidence):
    store, key, _, _ = evidence
    with pytest.raises(ValueError): store.ingest(key, "acknowledged")
    with pytest.raises(PermissionError): store.ingest(key, "failed", pod_uid="other", raw="private")
    assert read(store, key)["ingestion"]["state"] == "pending"


def test_retention_expiry_is_audited_and_blocks_reads(evidence):
    store, key, _, _ = evidence
    store.now = lambda: "2026-12-18T00:00:01+00:00"
    with pytest.raises(PermissionError): read(store, key)
    assert store.prune() == 1
    assert store.prune() == 0
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM evidence").fetchone()[0] == 0
        assert db.execute("SELECT action FROM audit WHERE action='delete'").fetchall() == [("delete",)]


def test_attempts_events_bounded_and_concurrent_updates_preserved(evidence):
    store, key, _, job = evidence
    store.observe(key, "re8ch", "job-1", job)
    def observe(i): store.observe(key, "re8ch", "job-1", pod(f"pod-{i}"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(observe, range(70)))
    body = read(store, key)
    assert len(body["attempts"]) == 64 and body["attemptsTruncated"]
    assert sorted(a["attempt"] for a in body["attempts"].values()) == list(range(1, 65))
    for i in range(40):
        store.event(key, "re8ch", {"metadata": {"uid": f"e-{i}"}, "regarding": {"namespace": "tenant-a", "uid": "job-1"}, "reason": "FailedScheduling", "note": "private"})
    body = read(store, key)
    assert len(body["events"]) == 32 and body["eventsTruncated"]
    with pytest.raises(PermissionError):
        store.event(key, "re8ch", {"regarding": {"namespace": "tenant-a", "uid": "other"}})


def test_begin_replay_preserves_existing_evidence(evidence):
    store, key, operation, job = evidence
    store.ssa(key, "admission", "accepted")
    assert store.begin(operation, [job]) == [key]
    assert read(store, key)["admission"] == "accepted"


def test_ingestion_ack_is_per_attempt(evidence):
    store, key, _, _ = evidence
    store.observe(key, "re8ch", "job-1", pod())
    store.ingest(key, "acknowledged", pod_uid="pod-1", stream_ref="stream-1")
    store.observe(key, "re8ch", "job-1", pod("pod-2"))
    assert read(store, key)["ingestion"]["state"] == "pending"
    store.ingest(key, "failed", pod_uid="pod-2")
    assert read(store, key)["ingestion"]["state"] == "failed"
    store.ingest(key, "acknowledged", pod_uid="pod-2", stream_ref="stream-2")
    assert read(store, key)["ingestion"]["state"] == "acknowledged"


def test_async_delivery_requires_exact_searchable_receipt_and_retries(evidence):
    store, key, _, _ = evidence
    assert store.deliver(lambda _: {"accepted": True}) == 0
    with store.connect() as db:
        assert db.execute("SELECT state FROM deliveries").fetchone()[0] == "failed"
    sent = []
    def sender(payload):
        # No SQLite transaction or release lock is held during slow delivery.
        store.ssa(key, "admission", "accepted")
        sent.append(payload)
        return {"id": payload["id"], "digest": payload["digest"], "searchable": True}
    assert store.deliver(sender) == 1
    # Mutation during send invalidates the prior snapshot digest.
    assert store.deliver(sender) == 1
    assert store.deliver(sender) == 0
    assert len(sent) == 2


def test_async_delivery_exception_does_not_leak_into_evidence(evidence):
    store, key, _, _ = evidence
    def broken(_): raise RuntimeError("password=private")
    assert store.deliver(broken) == 0
    assert "password" not in json.dumps(read(store, key))


def test_checkpoint_restores_after_runner_and_pod_deletion(evidence, tmp_path):
    store, key, _, job = evidence
    store.observe(key, "re8ch", "job-1", job)
    store.observe(key, "re8ch", "job-1", pod(), deleted=True)
    snapshot = store.snapshot("migration")
    recovered = EvidenceStore(tmp_path / "new-runner" / "evidence.sqlite", now=lambda: NOW)
    recovered.restore(snapshot, "migration")
    assert read(recovered, key)["attempts"]["pod-1"]["deleted"]
    snapshot["entries"][0]["secret"] = "must-not-restore"
    with pytest.raises(Exception):
        recovered.restore(snapshot, "migration")
