"""Retained Job evidence primitives; no cluster commands or raw log persistence.

Runtime adapters supply already-authorized watch events and ingestion receipts.
The release executor only writes intent and SSA outcomes to its local outbox.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

from unified_bundle import validate_schema


REASONS = frozenset({
    "Completed", "Error", "OOMKilled", "ContainerCannotRun", "DeadlineExceeded",
    "BackoffLimitExceeded", "ImagePullBackOff", "ErrImagePull", "InvalidImageName",
    "CreateContainerConfigError", "CreateContainerError", "CrashLoopBackOff",
    "FailedScheduling", "FailedMount", "FailedAttachVolume", "FailedCreate",
    "Scheduled", "Pulled", "Pulling", "Created", "Started", "Killing",
    "SuccessfulCreate", "SuccessfulDelete", "Evicted", "Preempted", "Forbidden",
})
STATES = frozenset({"pending", "acknowledged", "failed"})
DIAGNOSTIC_CODES = frozenset({"dependency-unavailable", "input-missing", "permission-denied",
                              "migration-failed", "configuration-invalid", "completed"})


def timestamp():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def reason(value):
    # Kubernetes messages and termination messages can contain credentials/rows.
    return value if value in REASONS else "Other"


def opaque(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value):
        raise ValueError("invalid evidence identifier")
    return value


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def event_time(value):
    if value is None:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.isoformat() if parsed.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


def count(value):
    return value if type(value) is int and 0 <= value <= 2147483647 else None


def evidence_id(operation_id, namespace, name):
    return hashlib.sha256(encode([operation_id, namespace, name]).encode()).hexdigest()


def log_tail(raw, limit=4096):
    """Fail-closed structured diagnostics: free text is never a safe log format.

    Accept only a fixed diagnostic code. All other fields/lines are suppressed,
    including messages attached to a recognized code. No Secret reads needed.
    """
    data = raw.encode() if isinstance(raw, str) else raw
    tail = data[-limit:]
    lines = tail.decode("utf-8", errors="replace").splitlines()
    if len(data) > limit and lines:
        lines = lines[1:]
    codes, suppressed = [], 0
    for line in lines:
        try:
            code = json.loads(line).get("diagnosticCode")
        except (ValueError, AttributeError):
            code = None
        if isinstance(code, str) and code in DIAGNOSTIC_CODES:
            codes.append({"diagnosticCode": code})
        else:
            suppressed += 1
    return {"tail": codes, "inputBytes": len(data), "limitBytes": limit,
            "truncated": len(data) > limit, "suppressedLines": suppressed,
            "redactionPolicy": "structured-diagnostic-codes/v1"}


class EvidenceStore:
    """Private durable outbox and tenant-filtered read model, independent of TTL.

    Owner and subject are supplied by the authenticated host, never HTTP input.
    Bindings map reviewed (cluster, namespace) pairs to their tenant authority.
    """

    def __init__(self, database: Path, bindings=None, now=timestamp):
        self.database, self.bindings, self.now = database, bindings or {}, now
        database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(database, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        database.chmod(0o600)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS evidence (id TEXT PRIMARY KEY, owner TEXT, cluster TEXT NOT NULL, namespace TEXT NOT NULL, body TEXT NOT NULL, expires TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS audit (at TEXT NOT NULL, subject TEXT NOT NULL, action TEXT NOT NULL, evidence_id TEXT NOT NULL, allowed INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS deliveries (id TEXT PRIMARY KEY, digest TEXT NOT NULL, state TEXT NOT NULL)")

    def connect(self):
        return sqlite3.connect(self.database, timeout=5)

    def begin(self, operation, objects):
        cluster = operation["target"].split("/", 1)[0]
        now = self.now()
        expires = (dt.datetime.fromisoformat(now) + dt.timedelta(days=14)).isoformat()
        rows = []
        for obj in objects:
            if obj["kind"] != "Job":
                continue
            namespace, name = obj["metadata"]["namespace"], obj["metadata"]["name"]
            key = evidence_id(operation["operationId"], namespace, name)
            body = {"schema": "job-evidence/v1", "id": key,
                    "operationId": operation["operationId"], "releaseId": operation["releaseId"],
                    "correlationId": operation["operationId"], "releaseDigest": operation["bundle"]["digest"],
                    "cluster": cluster, "namespace": namespace, "kind": "Job", "name": name,
                    "createdAt": now, "expiresAt": expires,
                    "workflow": {k: operation["github"][k] for k in ("repository", "workflow", "commit", "runId")},
                    "admission": "pending", "apply": "pending", "runtime": "pending",
                    "jobUid": None, "attempts": {}, "events": [],
                    "ingestion": {"state": "pending", "streamRef": None},
                    "retentionDays": 14, "redactionPolicy": "structured-diagnostic-codes/v1"}
            rows.append((key, self.bindings.get((cluster, namespace)), cluster, namespace, encode(body), expires))
        if rows:
            with self.connect() as db:
                db.executemany("INSERT OR IGNORE INTO evidence VALUES (?,?,?,?,?,?)", rows)
        return [row[0] for row in rows]

    def update(self, key, change):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body,expires FROM evidence WHERE id=?", (key,)).fetchone()
            if not row or row[1] <= self.now():
                raise LookupError("evidence unavailable")
            body = json.loads(row[0])
            change(body)
            db.execute("UPDATE evidence SET body=? WHERE id=?", (encode(body), key))

    def ssa(self, key, phase, state, category=None):
        if phase not in {"admission", "apply"} or state not in {"accepted", "rejected", "unknown"}:
            raise ValueError("invalid SSA evidence transition")
        def change(body):
            body[phase] = state
            if category:
                body[phase + "Category"] = category if category in {"forbidden", "conflict", "invalid", "not-found", "timeout"} else "rejected"
            if phase == "admission" and state == "rejected":
                body["runtime"] = "not-started"
                body["ingestion"] = {"state": "failed", "category": "not-started", "streamRef": None}
        self.update(key, change)

    def observe(self, key, cluster, job_uid, obj, deleted=False):
        """Trusted watch adapter binds exact Job owner UID before projecting fields."""
        opaque(job_uid)
        def change(body):
            meta = obj.get("metadata", {})
            if cluster != body["cluster"] or meta.get("namespace") != body["namespace"]:
                raise PermissionError("watch target mismatch")
            if body["jobUid"] not in {None, job_uid}:
                raise ValueError("Job UID changed; create another operation evidence")
            if obj.get("kind") == "Job":
                if meta.get("name") != body["name"] or meta.get("uid") != job_uid:
                    raise PermissionError("Job identity mismatch")
                if deleted and body.get("job"):
                    body["job"]["deleted"] = True
                    return
                status = obj.get("status", {})
                conditions = [c for c in status.get("conditions", []) if c.get("status") == "True"]
                body["job"] = {"failed": count(status.get("failed", 0)), "succeeded": count(status.get("succeeded", 0)),
                               "conditions": [{"type": c["type"] if c.get("type") in {"Complete", "Failed", "FailureTarget", "SuccessCriteriaMet"} else "Other",
                                               "reason": reason(c.get("reason"))} for c in conditions][:8],
                               "deleted": deleted}
                body["retryDecision"] = "exhausted" if any(c.get("type") == "Failed" for c in conditions) else "runtime-owned"
            elif obj.get("kind") == "Pod":
                owners = meta.get("ownerReferences", [])
                if not any(o.get("uid") == job_uid and o.get("kind") == "Job" and o.get("controller") is True for o in owners):
                    raise PermissionError("Pod owner mismatch")
                uid = opaque(meta["uid"])
                status = obj.get("status", {})
                containers = []
                for container in (status.get("initContainerStatuses", []) + status.get("containerStatuses", []))[:32]:
                    state = container.get("state", {})
                    mode = next((k for k in ("terminated", "waiting", "running") if k in state), "unknown")
                    details = state.get(mode, {})
                    image = re.search(r"sha256:[0-9a-f]{64}$", container.get("imageID", ""))
                    containers.append({"name": opaque(container["name"]), "state": mode,
                                       "restartCount": count(container.get("restartCount", 0)),
                                       "reason": reason(details.get("reason")), "exitCode": count(details.get("exitCode")),
                                       "imageDigest": image.group(0) if image else None,
                                       "containerId": container.get("containerID") if re.fullmatch(r"(?:containerd|docker|cri-o)://[0-9a-f]{64}", container.get("containerID", "")) else None,
                                       "startedAt": event_time(details.get("startedAt")), "finishedAt": event_time(details.get("finishedAt"))})
                if uid not in body["attempts"] and len(body["attempts"]) >= 64:
                    body["attemptsTruncated"] = True
                    return
                old = body["attempts"].get(uid)
                # DELETE tombstones may omit status; never erase terminal evidence.
                if deleted and old:
                    old["deleted"] = True
                else:
                    body["attempts"][uid] = {**({k: old[k] for k in ("logs", "ingestion") if k in old} if old else {}),
                                             "podUid": uid, "attempt": old["attempt"] if old else len(body["attempts"]) + 1,
                                             "containers": containers[:32], "deleted": deleted}
                    if not old and body["ingestion"]["state"] == "acknowledged":
                        body["ingestion"] = {"state": "pending", "streamRef": None}
            else:
                raise ValueError("unsupported watch object")
            body["jobUid"], body["runtime"] = job_uid, "observed"
        self.update(key, change)

    def event(self, key, cluster, obj):
        def change(body):
            ref = obj.get("regarding", obj.get("involvedObject", {}))
            if cluster != body["cluster"] or ref.get("namespace") != body["namespace"] or ref.get("uid") not in {body["jobUid"], *body["attempts"]} or not ref.get("uid"):
                raise PermissionError("event target mismatch")
            entry = {"uid": opaque(obj["metadata"]["uid"]), "objectUid": ref["uid"], "reason": reason(obj.get("reason"))}
            body["events"] = [e for e in body["events"] if e["uid"] != entry["uid"]] + [entry]
            body["eventsTruncated"] = body.get("eventsTruncated", False) or len(body["events"]) > 32
            body["events"] = body["events"][-32:]
        self.update(key, change)

    def ingest(self, key, state, *, pod_uid=None, raw=None, stream_ref=None, category=None):
        if state not in STATES or state == "acknowledged" and not stream_ref:
            raise ValueError("invalid ingestion receipt")
        if category is not None and category not in {"not-started", "no-searchable-records", "query-unavailable"}:
            raise ValueError("invalid ingestion category")
        def change(body):
            if pod_uid is not None:
                if pod_uid not in body["attempts"]:
                    raise PermissionError("log Pod UID mismatch")
                if raw is not None:
                    body["attempts"][pod_uid]["logs"] = log_tail(raw)
                body["attempts"][pod_uid]["ingestion"] = {"state": state, "streamRef": opaque(stream_ref) if stream_ref else None}
                if category:
                    body["attempts"][pod_uid]["ingestion"]["category"] = category
                receipts = [a.get("ingestion", {"state": "pending"}) for a in body["attempts"].values()]
                aggregate = "failed" if any(r["state"] == "failed" for r in receipts) else "pending" if any(r["state"] == "pending" for r in receipts) else "acknowledged"
                body["ingestion"] = {"state": aggregate, "streamRef": None}
            else:
                if state == "acknowledged":
                    raise ValueError("acknowledgement requires a Pod UID")
                body["ingestion"] = {"state": state, "streamRef": None}
        self.update(key, change)

    def read(self, key, *, subject, tenant, operator=False):
        opaque(key)
        with self.connect() as db:
            row = db.execute("SELECT owner,body,expires FROM evidence WHERE id=?", (key,)).fetchone()
            allowed = bool(row and row[2] > self.now() and (operator or tenant and tenant == row[0]))
            db.execute("INSERT INTO audit VALUES (?,?,?,?,?)", (self.now(), opaque(subject), "read", key, allowed))
        if not allowed:
            raise PermissionError("evidence unavailable")
        body = json.loads(row[1])
        if not operator:
            for field in ("workflow", "cluster", "releaseId"):
                body.pop(field, None)
        return body

    def prune(self):
        with self.connect() as db:
            rows = db.execute("SELECT id FROM evidence WHERE expires<=?", (self.now(),)).fetchall()
            for (key,) in rows:
                db.execute("INSERT INTO audit VALUES (?,?,?,?,?)", (self.now(), "retention", "delete", key, True))
                db.execute("DELETE FROM deliveries WHERE id=?", (key,))
            db.execute("DELETE FROM evidence WHERE expires<=?", (self.now(),))
        return len(rows)

    def snapshot(self, release_id, budget=256 * 1024):
        """Bounded private ConfigMap checkpoint, independent of Pod/Job lifetime."""
        with self.connect() as db:
            rows = db.execute("SELECT body FROM evidence WHERE expires>? ORDER BY expires DESC,id", (self.now(),)).fetchall()
        entries, omitted = [], 0
        for (encoded,) in rows:
            body = json.loads(encoded)
            if body["releaseId"] != release_id:
                continue
            # A single noisy Job must not exhaust the accepted-state ConfigMap.
            while len(encode(body).encode()) > 32 * 1024 and body["attempts"]:
                del body["attempts"][next(iter(body["attempts"]))]
                body["snapshotTruncated"] = True
            validate_schema(body, "job-evidence.schema.json")
            if len(entries) >= 64 or len(encode(entries + [body]).encode()) > budget - 128:
                omitted += 1
            else:
                entries.append(body)
        return {"schema": "job-evidence-checkpoint/v1", "entries": entries, "omitted": omitted}

    def restore(self, snapshot, release_id):
        if (set(snapshot) != {"schema", "entries", "omitted"}
                or snapshot["schema"] != "job-evidence-checkpoint/v1"
                or not isinstance(snapshot["entries"], list) or len(snapshot["entries"]) > 64
                or len(encode(snapshot).encode()) > 256 * 1024
                or type(snapshot["omitted"]) is not int or snapshot["omitted"] < 0):
            raise ValueError("invalid evidence checkpoint")
        rows = []
        for body in snapshot["entries"]:
            validate_schema(body, "job-evidence.schema.json")
            if (body["releaseId"] != release_id or body["id"] != evidence_id(body["operationId"], body["namespace"], body["name"])
                    or body["correlationId"] != body["operationId"]
                    or dt.datetime.fromisoformat(body["expiresAt"]) - dt.datetime.fromisoformat(body["createdAt"]) != dt.timedelta(days=14)):
                raise ValueError("evidence checkpoint binding mismatch")
            if body["expiresAt"] <= self.now():
                continue
            owner = self.bindings.get((body["cluster"], body["namespace"]))
            rows.append((body["id"], owner, body["cluster"], body["namespace"], encode(body), body["expiresAt"]))
        with self.connect() as db:
            db.executemany("INSERT OR IGNORE INTO evidence VALUES (?,?,?,?,?,?)", rows)

    def deliver(self, sender, limit=32):
        """Run from the asynchronous worker, never from SSA or its release lock.

        sender must return the exact searchable payload digest, not just HTTP 2xx.
        Failure remains retryable. A concurrently updated snapshot is sent again.
        """
        if not 1 <= limit <= 32:
            raise ValueError("invalid delivery batch limit")
        with self.connect() as db:
            rows = db.execute("SELECT id,owner,body FROM evidence WHERE expires>? ORDER BY id", (self.now(),)).fetchall()
        sent = 0
        for key, owner, encoded in rows:
            body_digest = hashlib.sha256(encoded.encode()).hexdigest()
            with self.connect() as db:
                prior = db.execute("SELECT digest,state FROM deliveries WHERE id=?", (key,)).fetchone()
                if prior == (body_digest, "acknowledged"):
                    continue
                db.execute("INSERT OR REPLACE INTO deliveries VALUES (?,?,?)", (key, body_digest, "pending"))
            try:
                ack = sender({"id": key, "digest": body_digest, "tenant": owner, "envelope": json.loads(encoded)})
                if ack != {"id": key, "digest": body_digest, "searchable": True}:
                    raise ValueError("evidence ingestion acknowledgement mismatch")
                state = "acknowledged"
                sent += 1
            except Exception:
                # Transport exceptions can contain credentials or response bodies.
                state = "failed"
            with self.connect() as db:
                db.execute("UPDATE deliveries SET state=? WHERE id=? AND digest=?", (state, key, body_digest))
            limit -= 1
            if limit == 0:
                break
        return sent
