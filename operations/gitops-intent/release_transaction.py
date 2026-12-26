"""Release journal on the existing coordinator store; never a Kubernetes writer.

Evidence methods are for authenticated workflow/receipt adapters, not client
request bodies. The host derives tenant and verifies evidence before calling.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import math
import sqlite3

from plan import canonical, validate


def sha(value):
    return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()


def stamp(value):
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("evidence timestamps require a timezone")
    return parsed


class Transactions:
    def __init__(self, store, now=None):
        self.db = store.connection
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS release_transactions
            (id TEXT PRIMARY KEY, tenant TEXT NOT NULL, body TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS release_reservations
            (scope TEXT PRIMARY KEY, transaction_id TEXT NOT NULL, attempt_id TEXT NOT NULL);
        """)

    @contextlib.contextmanager
    def edit(self, tenant, transaction_id):
        # Serialize only the short journal CAS, never signing, network calls or approvals.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            value = self.get(tenant, transaction_id)
            yield value
            validate(value, "release-transaction.schema.json")
            self.db.execute("UPDATE release_transactions SET body=? WHERE id=?",
                            (json.dumps(value, sort_keys=True), transaction_id))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def get(self, tenant, transaction_id):
        row = self.db.execute("SELECT body FROM release_transactions WHERE id=? AND tenant=?",
                              (transaction_id, tenant)).fetchone()
        if row is None:
            raise ValueError("transaction is unknown in this organization")
        return json.loads(row[0])

    def create(self, tenant, inputs):
        validate(inputs, "release-transaction-input.schema.json")
        identity = {"tenant": tenant, "inputs": inputs}
        transaction_id = "txn_" + sha(identity)[7:]
        now = self.now().isoformat()
        value = {"apiVersion": "delivery.re8ch.com/release-transaction/v1alpha1",
                 "transactionId": transaction_id, "transactionDigest": sha(identity),
                 "tenant": tenant, "inputs": inputs, "state": "Draft", "events": [],
                 "approvals": [], "attempts": [], "createdAt": now, "updatedAt": now}
        validate(value, "release-transaction.schema.json")
        self.db.execute("INSERT OR IGNORE INTO release_transactions VALUES (?,?,?)",
                        (transaction_id, tenant, json.dumps(value, sort_keys=True)))
        self.db.commit()
        return self.get(tenant, transaction_id)

    def event(self, value, state, evidence):
        now = self.now().isoformat()
        elapsed = (self.now() - stamp(value["updatedAt"])).total_seconds()
        if elapsed < 0:
            raise ValueError("journal clock moved backwards")
        value["events"].append({"from": value["state"], "to": state, "at": now,
                                "durationSeconds": elapsed, "evidenceRef": evidence})
        value.update(state=state, updatedAt=now)

    def advance(self, tenant, transaction_id, stage, evidence_ref):
        """Trusted compiler/signature verifier reports stages for these immutable inputs."""
        previous = {"Validated": "Draft", "Signed": "Validated"}
        if stage not in previous or not evidence_ref:
            raise ValueError("unsupported stage or missing evidence")
        with self.edit(tenant, transaction_id) as value:
            if value["state"] == stage:
                return value
            if value["state"] != previous[stage]:
                raise ValueError("stage is out of order")
            self.event(value, stage, evidence_ref)
        return value

    def preflight(self, tenant, transaction_id, evidence):
        """#4138 adapter: exact transaction + immutable lock, fresh live observations."""
        validate(evidence, "release-transaction-preflight.schema.json")
        with self.edit(tenant, transaction_id) as value:
            if value["state"] not in {"Signed", "AwaitingPrerequisite", "ReadyToExecute", "AwaitingApproval"}:
                raise ValueError("preflight cannot clear an execution or unknown result")
            self.bound(value, evidence)
            if evidence["dependencyLockDigest"] != value["inputs"]["dependencyLockDigest"]:
                raise ValueError("preflight refers to another dependency lock")
            if not stamp(evidence["observedAt"]) <= self.now() < stamp(evidence["expiresAt"]):
                raise ValueError("preflight is stale or not yet valid")
            value["preflight"] = evidence
            self.event(value, ("AwaitingApproval" if value["state"] == "AwaitingApproval" else
                               "AwaitingPrerequisite" if evidence["blockers"] else "ReadyToExecute"),
                       evidence["evidenceRef"])
        return value

    @staticmethod
    def bound(value, evidence):
        if evidence["transactionDigest"] != value["transactionDigest"]:
            raise ValueError("evidence belongs to another immutable transaction")

    def ready(self, value):
        evidence = value.get("preflight")
        return (evidence is not None and not evidence["blockers"]
                and stamp(evidence["observedAt"]) <= self.now() < stamp(evidence["expiresAt"]))

    def approve(self, tenant, transaction_id, approval):
        """Protected-stage adapter only; single-operator is an explicit audited policy."""
        validate(approval, "release-transaction-approval.schema.json")
        with self.edit(tenant, transaction_id) as value:
            self.bound(value, approval)
            if value["state"] not in {"ReadyToExecute", "AwaitingApproval"} or not self.ready(value):
                raise ValueError("prove current prerequisites before requesting execute approval")
            if not stamp(approval["approvedAt"]) <= self.now() < stamp(approval["expiresAt"]):
                raise ValueError("approval is expired or not yet valid")
            prior = next((a for a in value["approvals"] if a["id"] == approval["id"]), None)
            if prior and prior != approval:
                raise ValueError("approval evidence is immutable")
            if prior is None:
                value["approvals"].append(approval)
        return value

    def revoke(self, tenant, transaction_id, approval_id, evidence_ref):
        with self.edit(tenant, transaction_id) as value:
            approval = next(a for a in value["approvals"] if a["id"] == approval_id)
            approval["revokedBy"] = evidence_ref
        return value

    def status(self, tenant, transaction_id):
        value = self.get(tenant, transaction_id)
        approval = any(not a.get("revokedBy") and stamp(a["approvedAt"]) <= self.now() < stamp(a["expiresAt"])
                       for a in value["approvals"])
        ready = value["state"] == "ReadyToExecute" and self.ready(value)
        state = value["state"]
        if state == "AwaitingApproval":
            action = "wait for the protected workflow approval; this attempt is reserved"
        elif state in {"Executing", "OutcomeUnknown"}:
            action = "inspect attempt and reconcile exact target; do not retry or release reservation"
        elif state in {"Applied", "ReadBackVerified"}:
            action = "collect target readback and consumer plus negative authorization probes"
        elif state == "ConsumerVerified":
            action = "complete; use fresh readback comparison to prove replay is a no-op"
        elif not ready:
            action = "satisfy prerequisites and refresh preflight for the same signed digest"
        elif not approval:
            action = "request protected execute approval for this transaction digest"
        else:
            action = "resume the same signed artifact through the bounded executor"
        return {**value, "canResume": ready, "nextAction": action,
                "mutationBoundary": value["inputs"]["inventory"],
                "blockers": value.get("preflight", {}).get("blockers", [])}

    def request(self, tenant, method, transaction_id, body=None, *, dispatch=None, compare=None):
        """Thin API adapter. Tenant MUST come from verified host identity.

        The host mounts GET /v1/gitops/transactions/{id} and POST .../{id}/resume.
        Evidence/approval methods deliberately have no client-facing route.
        dispatch must implement the reviewed protected resume path, not publish.
        """
        if method == "GET":
            return self.status(tenant, transaction_id)
        if (method != "POST" or not isinstance(body, dict)
                or set(body) != {"transactionDigest", "idempotencyKey"}
                or not isinstance(body["transactionDigest"], str)
                or not isinstance(body["idempotencyKey"], str)):
            raise ValueError("unsupported transaction request")
        current = self.get(tenant, transaction_id)
        if current["transactionDigest"] != body["transactionDigest"]:
            raise ValueError("resume digest mismatch; inspect status again")
        if current["state"] == "ConsumerVerified":
            if compare is None:
                raise ValueError("fresh target comparison is required to prove a no-op replay")
            return self.noop(tenant, transaction_id, compare(current))
        if dispatch is None:
            raise ValueError("protected resume adapter is unavailable; inspect status without dispatch")
        reserved = self.resume(tenant, transaction_id, body["transactionDigest"], body["idempotencyKey"])
        if reserved["dispatch"]:
            try:
                evidence_ref = dispatch(reserved)
                if not isinstance(evidence_ref, str) or not evidence_ref:
                    raise ValueError("dispatch acknowledgement missing")
                with self.edit(tenant, transaction_id) as value:
                    self.event(value, value["state"], evidence_ref)
            except Exception:
                # workflow_dispatch can succeed even if its response is lost.
                # Never expose response bodies, credentials or exception diagnostics.
                self.result(tenant, transaction_id, reserved["attempt"]["id"],
                            "partial-or-unknown", "dispatch-response-unknown")
        return self.status(tenant, transaction_id)

    def noop(self, tenant, transaction_id, evidence):
        """Read-only adapter wraps existing accepted-state + SSA comparison, not digest equality."""
        validate(evidence, "release-transaction-verification.schema.json")
        with self.edit(tenant, transaction_id) as value:
            self.bound(value, evidence)
            if (value["state"] != "ConsumerVerified" or not evidence["readback"]
                    or evidence["attemptId"] != value["attempts"][-1]["id"]
                    or not self.now() - dt.timedelta(seconds=60) <= stamp(evidence["observedAt"]) <= self.now()):
                raise ValueError("fresh aligned accepted-state and owned-object comparison required")
            if not evidence["consumerProbe"] or not evidence["negativeAuthorizationProbe"]:
                raise ValueError("fresh consumer and negative authorization probes required")
            self.consumer_evidence(value, evidence)
            self.event(value, "ConsumerVerified", evidence["evidenceRef"])
        return {**self.status(tenant, transaction_id), "disposition": "no-op"}

    def resume(self, tenant, transaction_id, transaction_digest, idempotency_key):
        """Reserve an attempt before dispatch. A lost dispatch response is NOT retryable.

        The host dispatches the returned immutable attempt through its pinned workflow;
        a repeat key returns that attempt without dispatch permission (dispatch=False).
        """
        if not isinstance(idempotency_key, str) or not 16 <= len(idempotency_key) <= 128:
            raise ValueError("idempotency key must contain 16 to 128 characters")
        with self.edit(tenant, transaction_id) as value:
            if value["transactionDigest"] != transaction_digest:
                raise ValueError("resume digest mismatch; inspect status again")
            prior = next((a for a in value["attempts"] if a["key"] == idempotency_key), None)
            if prior:
                return {"dispatch": False, "attempt": prior}
            view = self.status(tenant, transaction_id)
            if not view["canResume"]:
                raise ValueError(view["nextAction"])
            attempt = {"id": "attempt_" + sha([transaction_id, idempotency_key])[7:],
                       "key": idempotency_key, "startedAt": self.now().isoformat(),
                       "state": "AwaitingApproval"}
            # Same cluster/authority is exclusive across organizations. Distinct
            # authorities and clusters remain concurrent; no network under this lock.
            scope = sha([value["inputs"]["clusterRef"], value["inputs"]["authority"]])
            try:
                self.db.execute("INSERT INTO release_reservations VALUES (?,?,?)",
                                (scope, transaction_id, attempt["id"]))
            except sqlite3.IntegrityError:
                raise ValueError("cluster authority has an unresolved execution") from None
            value["attempts"].append(attempt)
            self.event(value, "AwaitingApproval", attempt["id"])
        return {"dispatch": True, "attempt": attempt, "inputs": value["inputs"],
                "transactionDigest": transaction_digest}

    def claim_dispatch(self, tenant, transaction_id, transaction_digest, attempt_id):
        with self.edit(tenant, transaction_id) as value:
            if value["transactionDigest"] != transaction_digest or not value["attempts"]:
                raise ValueError("dispatch claim transaction mismatch")
            attempt = value["attempts"][-1]
            if (value["state"] != "AwaitingApproval" or attempt["id"] != attempt_id
                    or attempt.get("dispatchClaimed")):
                raise ValueError("dispatch attempt already claimed or no longer pending")
            attempt["dispatchClaimed"] = True
        return {"claimed": True}

    def execute_start(self, tenant, transaction_id, attempt_id, approval, run_ref):
        existing = self.get(tenant, transaction_id)
        if existing["state"] == "Executing" and existing["attempts"][-1].get("runRef") == run_ref:
            attempt = existing["attempts"][-1]
            if attempt["id"] != attempt_id or not any(a["id"] == approval["id"] and not a.get("revokedBy")
                    and stamp(a["approvedAt"]) <= self.now() < stamp(a["expiresAt"]) for a in existing["approvals"]):
                raise ValueError("execution approval or attempt differs")
            return existing
        self.approve(tenant, transaction_id, approval)
        with self.edit(tenant, transaction_id) as value:
            attempt = value["attempts"][-1]
            if attempt["id"] != attempt_id:
                raise ValueError("execution attempt mismatch")
            if attempt.get("runRef") and attempt["runRef"] != run_ref:
                raise ValueError("execution belongs to another workflow run")
            if attempt["state"] == "Executing":
                return value
            if attempt["state"] != "AwaitingApproval":
                raise ValueError("execution is not awaiting protected approval")
            if not any(a["id"] == approval["id"] and a == approval and not a.get("revokedBy")
                       and stamp(a["approvedAt"]) <= self.now() < stamp(a["expiresAt"]) for a in value["approvals"]):
                raise ValueError("protected approval was revoked or expired before execution")
            if not self.ready(value):
                raise ValueError("refresh prerequisites before execution")
            attempt.update(state="Executing", runRef=run_ref)
            self.event(value, "Executing", run_ref)
        return value

    def result(self, tenant, transaction_id, attempt_id, outcome, evidence_ref):
        """Trusted executor checkpoint: pre-mutation Forbidden is resumable.

        Any possible mutation, timeout, cancellation after dispatch or partial apply
        stays unknown. A migration compensation requires its own reviewed release.
        """
        states = {"prerequisite-denied-before-mutation": "AwaitingPrerequisite",
                  "artifact-invalid-before-mutation": "Rejected",
                  "cancelled-before-mutation": "Cancelled",
                  "applied": "Applied", "partial-or-unknown": "OutcomeUnknown"}
        if outcome not in states or not evidence_ref:
            raise ValueError("unsupported executor checkpoint")
        with self.edit(tenant, transaction_id) as value:
            attempt = next(a for a in value["attempts"] if a["id"] == attempt_id)
            state = states[outcome]
            if attempt is not value["attempts"][-1]:
                raise ValueError("stale or completed attempt")
            if attempt["state"] == state:
                return value
            if attempt["state"] not in {"AwaitingApproval", "Executing", "OutcomeUnknown"}:
                raise ValueError("stale or completed attempt")
            attempt.update(state=state, finishedAt=self.now().isoformat(), evidenceRef=evidence_ref)
            self.event(value, state, evidence_ref)
            if state != "OutcomeUnknown":
                self.db.execute("DELETE FROM release_reservations WHERE transaction_id=? AND attempt_id=?",
                                (transaction_id, attempt_id))
            if state == "AwaitingPrerequisite":
                value.pop("preflight", None)
        return value

    def verify(self, tenant, transaction_id, evidence):
        """Authenticated receipt/probe adapters (#3403); readiness alone is insufficient."""
        validate(evidence, "release-transaction-verification.schema.json")
        with self.edit(tenant, transaction_id) as value:
            self.bound(value, evidence)
            if not value["attempts"] or evidence["attemptId"] != value["attempts"][-1]["id"]:
                raise ValueError("verification is for a stale attempt")
            if value["state"] not in {"Applied", "ReadBackVerified", "ConsumerVerified"}:
                raise ValueError("verification requires a proven complete apply")
            if not stamp(value["attempts"][-1]["startedAt"]) <= stamp(evidence["observedAt"]) <= self.now():
                raise ValueError("verification predates the attempt")
            if value["state"] == "ConsumerVerified":
                if value.get("verification") == evidence:
                    return value
                raise ValueError("completed verification is immutable; collect replay evidence separately")
            if value.get("verification") and stamp(evidence["observedAt"]) < stamp(value["verification"]["observedAt"]):
                raise ValueError("verification observation regressed")
            self.consumer_evidence(value, evidence)
            value["verification"] = evidence
            if evidence["readback"]:
                state = ("ConsumerVerified" if evidence["consumerProbe"] and evidence["negativeAuthorizationProbe"]
                         else "ReadBackVerified")
                self.event(value, state, evidence["evidenceRef"])
        return value

    @staticmethod
    def consumer_evidence(value, evidence):
        expected = value["inputs"].get("consumerExpectation")
        if not expected or not evidence["consumerProbe"]:
            return
        actual = evidence.get("consumer") or {}
        if expected.get("kind") == "release-projection":
            artifact = value["inputs"]["artifact"]
            if (actual.get("kind") != "release-projection" or actual.get("schemaHash") != expected["schemaHash"]
                    or actual.get("transactionDigest") != value["transactionDigest"]
                    or actual.get("attemptId") != evidence["attemptId"]
                    or actual.get("artifactDigest") != artifact["reference"].rsplit("@", 1)[1]
                    or actual.get("payloadDigest") != artifact["payloadDigest"]
                    or actual.get("sourceCommit") != artifact["sourceCommit"]
                    or actual.get("clusterBindingDigest") != value["inputs"]["clusterBindingDigest"]
                    or any(actual.get(k) is not True for k in ("readbackPassed", "invocationPassed", "denialPassed"))
                    or not stamp(value["attempts"][-1]["startedAt"]) <= stamp(actual["runCreatedAt"]) <= stamp(actual["startedAt"]) <= stamp(actual["observedAt"])):
                raise ValueError("fresh target-bound real release projection consumer proof required")
            return
        if (actual.get("descriptorEpoch") != expected["descriptorEpoch"]
                or actual.get("schemaHash") != expected["schemaHash"]
                or actual.get("tool") != expected["tool"]
                or actual.get("freshSession") is not True
                or actual.get("consumerAcknowledged") is not True
                or actual.get("invocationPassed") is not True
                or actual.get("denialPassed") is not True
                or actual.get("catalogComplete") is not True):
            raise ValueError("fresh consumer epoch, schema, invocation and denial evidence required")

    def closure_preflight(self, tenant, transaction_id, report, evidence_ref, *, max_age=60):
        """Normalize #4138's verified report; host calls its real observe adapter first."""
        value = self.get(tenant, transaction_id)
        inputs = value["inputs"]
        scope = {"organization": tenant, "cluster": inputs["clusterRef"],
                 "namespace": inputs.get("namespace"), "clusterBindingDigest": inputs["clusterBindingDigest"]}
        checked = report.get("checkedAt")
        if (not inputs.get("namespace") or report.get("scope") != scope
                or report.get("productDigest") != inputs["artifact"]["reference"].rsplit("@", 1)[1]
                or report.get("lockDigest") != inputs["dependencyLockDigest"]
                or type(checked) not in (int, float) or not math.isfinite(checked)
                or not 0 <= self.now().timestamp() - checked <= max_age
                or not 0 < max_age <= 300
                or type(report.get("ready")) is not bool
                or not isinstance(report.get("failures"), list)
                or report["ready"] != (not report["failures"])):
            raise ValueError("dependency closure report is stale or bound to another release")
        blockers = [{"code": failure["reason"], "owner": failure["repository"],
                     "evidenceRef": evidence_ref,
                     "nextAction": "advance " + failure["id"] + " through " + failure["workflow"]}
                    for failure in report["failures"]]
        return self.preflight(tenant, transaction_id, {
            "transactionDigest": value["transactionDigest"],
            "dependencyLockDigest": inputs["dependencyLockDigest"],
            "observedAt": dt.datetime.fromtimestamp(checked, dt.timezone.utc).isoformat(),
            "expiresAt": dt.datetime.fromtimestamp(checked + max_age, dt.timezone.utc).isoformat(),
            "evidenceRef": evidence_ref, "blockers": blockers})

    def cancel(self, tenant, transaction_id, evidence_ref):
        with self.edit(tenant, transaction_id) as value:
            if value["state"] not in {"Draft", "Validated", "Signed", "ReadyToExecute", "AwaitingPrerequisite"}:
                raise ValueError("cancellation after dispatch requires executor mutation-boundary evidence")
            self.event(value, "Cancelled", evidence_ref)
        return value
