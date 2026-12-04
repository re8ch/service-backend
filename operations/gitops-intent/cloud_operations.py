#!/usr/bin/env python3
"""Durable GitOps intent coordinator; it dispatches reviewed workflows, never Kubernetes."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import secrets
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

import yaml

from plan import (
    PROFILES,
    build_plan,
    canonical,
    resolve_profile,
    safe_repo_path,
    validate,
)


def compact(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def identifier(prefix: str, value: object) -> str:
    return prefix + hashlib.sha256(canonical(value)).hexdigest()[:24]


class GitHubDispatcher:
    """The only mutating adapter: dispatch one workflow already pinned by the contract."""

    def __init__(self, token: str, api_url: str = "https://api.github.com") -> None:
        self.token = token
        self.api_url = api_url.rstrip("/")

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(
            self.api_url + path,
            data=None if body is None else compact(body).encode(),
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return {} if response.status == 204 else json.load(response)
        except urllib.error.HTTPError as error:
            raise ValueError(
                f"GitHub rejected workflow request ({error.code})"
            ) from None

    def dispatch(self, repository: str, workflow: str, inputs: dict) -> str:
        self._request(
            "POST",
            f"/repos/{repository}/actions/workflows/{Path(workflow).name}/dispatches",
            {"ref": "main", "inputs": inputs},
        )
        # workflow_dispatch does not return a run id. The correlation id is supplied as an
        # input-compatible idempotency marker and resolved by the cloud event intake.
        return "pending-event-correlation"

    def status(self, _repository: str, _run_id: str) -> dict:
        return {"phase": "queued"}


class Store:
    def __init__(self, path: Path) -> None:
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
          CREATE TABLE IF NOT EXISTS plans
            (plan_id TEXT PRIMARY KEY, body TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS operations
            (operation_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
             body TEXT NOT NULL, created_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS receipts
            (operation_id TEXT PRIMARY KEY, receipt_id TEXT NOT NULL UNIQUE, body TEXT NOT NULL,
             functional TEXT NOT NULL);
        """)
        receipt_columns = {
            row[1] for row in self.connection.execute("PRAGMA table_info(receipts)")
        }
        if "receipt_id" not in receipt_columns:
            self.connection.execute("ALTER TABLE receipts ADD COLUMN receipt_id TEXT")
            self.connection.execute(
                "ALTER TABLE receipts ADD COLUMN functional TEXT NOT NULL DEFAULT '{}'"
            )
            self.connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS receipts_receipt_id ON receipts(receipt_id)"
            )
            self.connection.commit()

    def put_plan(
        self, plan: dict, now: dt.datetime, ttl: dt.timedelta = dt.timedelta(minutes=15)
    ) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO plans VALUES (?,?,?,?)",
            (plan["planId"], compact(plan), now.isoformat(), (now + ttl).isoformat()),
        )
        self.connection.commit()

    def plan(self, plan_id: str, now: dt.datetime) -> dict:
        row = self.connection.execute(
            "SELECT * FROM plans WHERE plan_id=?", (plan_id,)
        ).fetchone()
        if row is None:
            raise ValueError("plan is unknown")
        if now >= dt.datetime.fromisoformat(row["expires_at"]):
            raise ValueError("plan is expired; run gitops plan again")
        return json.loads(row["body"])

    def operation_for_key(self, key: str) -> dict | None:
        row = self.connection.execute(
            "SELECT body FROM operations WHERE idempotency_key=?", (key,)
        ).fetchone()
        return None if row is None else json.loads(row["body"])

    def put_operation(self, operation: dict, key: str, now: dt.datetime) -> None:
        self.connection.execute(
            "INSERT INTO operations VALUES (?,?,?,?,?)",
            (
                operation["operationId"],
                operation["planId"],
                key,
                compact(operation),
                now.isoformat(),
            ),
        )
        self.connection.commit()

    def operation(self, operation_id: str) -> dict:
        row = self.connection.execute(
            "SELECT body FROM operations WHERE operation_id=?", (operation_id,)
        ).fetchone()
        if row is None:
            raise ValueError("operation is unknown")
        return json.loads(row["body"])

    def bind_executor_operation(
        self, operation_id: str, executor_operation_id: str
    ) -> None:
        operation = self.operation(operation_id)
        operation["executorOperationId"] = executor_operation_id
        validate(operation, "gitops-operation.schema.json")
        self.connection.execute(
            "UPDATE operations SET body=? WHERE operation_id=?",
            (compact(operation), operation_id),
        )
        self.connection.commit()

    def receipt(self, operation_id: str) -> dict | None:
        row = self.connection.execute(
            "SELECT body,functional FROM receipts WHERE operation_id=?", (operation_id,)
        ).fetchone()
        if row is None:
            return None
        return {**json.loads(row["body"]), "functional": json.loads(row["functional"])}

    def put_receipt(self, receipt: dict, functional: dict) -> None:
        validate(receipt, "cluster-release-receipt.schema.json")
        if (
            functional.get("status") != "passed"
            or not functional.get("probe")
            or not functional.get("observedAt")
        ):
            raise ValueError(
                "receipt requires an authenticated successful functional probe"
            )
        operation = self.operation_by_release_uuid(receipt["release"]["operationId"])
        if operation is None:
            raise ValueError("receipt operation is not registered")
        self.connection.execute(
            "INSERT INTO receipts(operation_id,receipt_id,body,functional) VALUES (?,?,?,?)",
            (
                operation["operationId"],
                receipt["receiptId"],
                compact(receipt),
                compact(functional),
            ),
        )
        self.connection.commit()

    def operation_by_release_uuid(self, release_uuid: str) -> dict | None:
        # Cluster receipts carry the executor UUID. The cloud operation records it after
        # GitHub callback correlation under github.runId until a dedicated column exists.
        rows = self.connection.execute("SELECT body FROM operations").fetchall()
        for row in rows:
            operation = json.loads(row["body"])
            if operation.get("executorOperationId") == release_uuid:
                return operation
        return None

    def receipt_by_id(self, receipt_id: str) -> tuple[dict, dict, dict]:
        row = self.connection.execute(
            "SELECT operation_id,body,functional FROM receipts WHERE receipt_id=?",
            (receipt_id,),
        ).fetchone()
        if row is None:
            raise ValueError("rollback receipt is unknown")
        return (
            self.operation(row["operation_id"]),
            json.loads(row["body"]),
            json.loads(row["functional"]),
        )

    def latest_receipt_sequence(self, release_id: str) -> int:
        rows = self.connection.execute("SELECT body FROM receipts").fetchall()
        return max(
            (
                json.loads(row["body"])["release"]["sequence"]
                for row in rows
                if json.loads(row["body"])["release"]["id"] == release_id
            ),
            default=0,
        )

    def plan_for_operation(self, operation: dict) -> dict:
        row = self.connection.execute(
            "SELECT body FROM plans WHERE plan_id=?", (operation["planId"],)
        ).fetchone()
        if row is None:
            raise ValueError("operation plan is unavailable")
        return json.loads(row["body"])


class Coordinator:
    def __init__(
        self,
        store: Store,
        dispatcher,
        *,
        now: Callable[[], dt.datetime] | None = None,
        rollback_key: bytes | None = None,
    ) -> None:
        self.store, self.dispatcher = store, dispatcher
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.rollback_key = rollback_key
        # Shares the existing durable coordinator connection; no new service or writer.
        from release_transaction import Transactions
        self.transactions = Transactions(store, self.now)

    def register_plan(self, request: dict, *, rendered: bytes | None = None) -> dict:
        plan = build_plan(request, rendered=rendered)
        self.store.put_plan(plan, self.now())
        return plan

    def _revalidate(self, plan: dict, *, rendered: bytes | None = None) -> dict:
        request = {
            "apiVersion": "delivery.re8ch.com/gitops-plan-request/v1alpha1",
            "service": plan["service"],
            "environment": plan["environment"],
            "source": {
                "repository": plan["source"]["repository"],
                "commit": plan["source"]["commit"],
            },
        }
        current = build_plan(request, rendered=rendered)
        if current != plan:
            raise ValueError(
                "plan is stale because reviewed source, contract, target, or inventory changed"
            )
        return current

    def apply(self, request: dict, *, rendered: bytes | None = None) -> dict:
        validate(request, "gitops-apply-request.schema.json")
        existing = self.store.operation_for_key(request["idempotencyKey"])
        if existing:
            if existing["planId"] != request["planId"]:
                raise ValueError("idempotency key is already bound to another plan")
            return existing
        plan = self.store.plan(request["planId"], self.now())
        if plan["planDigest"] != request["planDigest"]:
            raise ValueError("plan digest does not match the registered plan")
        self._revalidate(plan, rendered=rendered)
        contract_ref, _ = resolve_profile(
            plan["service"], plan["environment"], PROFILES
        )
        contract = yaml.safe_load(
            safe_repo_path(contract_ref, label="contract").read_text()
        )
        provenance = contract["spec"]["provenance"]
        if (
            provenance["repository"] != plan["source"]["repository"]
            or provenance["ref"] != "refs/heads/main"
            or provenance["workflow"]
            not in {
                ".github/workflows/unified-release.yml",
                ".github/workflows/main-domain-release.yml",
            }
        ):
            raise ValueError(
                "reviewed profile does not authorize a supported protected workflow"
            )
        inputs = {"contract": contract_ref, "execute": True}
        run_id = self.dispatcher.dispatch(
            provenance["repository"], provenance["workflow"], inputs
        )
        operation = {
            "apiVersion": "delivery.re8ch.com/gitops-operation/v1alpha1",
            "operationId": identifier(
                "op_", {"planId": plan["planId"], "key": request["idempotencyKey"]}
            ),
            "planId": plan["planId"],
            "releaseId": plan["release"]["id"],
            "target": plan["target"],
            "requestedDigest": plan["inventoryDigest"],
            "phase": "queued",
            "github": {
                "repository": provenance["repository"],
                "workflow": provenance["workflow"],
                "ref": "main",
                "runId": run_id,
            },
        }
        validate(operation, "gitops-operation.schema.json")
        self.store.put_operation(operation, request["idempotencyKey"], self.now())
        return operation

    def rollback(self, request: dict) -> dict:
        validate(request, "gitops-rollback-request.schema.json")
        if not self.rollback_key or len(self.rollback_key) < 32:
            raise ValueError("rollback authorization signer is unavailable")
        existing = self.store.operation_for_key(request["idempotencyKey"])
        if existing:
            if existing.get("sourceOperationId") != request["sourceOperationId"]:
                raise ValueError(
                    "idempotency key is already bound to another operation"
                )
            return existing
        source_operation = self.store.operation(request["sourceOperationId"])
        source_receipt = self.store.receipt(source_operation["operationId"])
        if source_receipt is None:
            raise ValueError("source operation has no authenticated cluster receipt")
        candidate_operation, candidate, functional = self.store.receipt_by_id(
            request["receiptId"]
        )
        source_plan = self.store.plan_for_operation(source_operation)
        candidate_plan = self.store.plan_for_operation(candidate_operation)
        same_profile = all(
            source_plan[key] == candidate_plan[key]
            for key in ("service", "environment")
        )
        same_target = (
            source_receipt["cluster"] == candidate["cluster"]
            and source_plan["target"] == candidate_plan["target"]
        )
        if not same_profile or not same_target:
            raise ValueError(
                "rollback receipt belongs to another service, environment, cluster, or binding"
            )
        if candidate["release"]["id"] != source_receipt["release"]["id"]:
            raise ValueError("rollback receipt belongs to another release")
        if source_receipt["release"]["sequence"] != self.store.latest_receipt_sequence(
            candidate["release"]["id"]
        ):
            raise ValueError(
                "source operation is stale; refresh status before rollback"
            )
        if candidate["release"]["sequence"] >= source_receipt["release"]["sequence"]:
            raise ValueError(
                "rollback candidate must precede the current accepted operation"
            )
        if (
            candidate["result"]["outcome"] != "healthy"
            or candidate["result"]["health"]["status"] != "healthy"
            or functional.get("status") != "passed"
        ):
            raise ValueError("rollback candidate is not healthy and functional")
        now = self.now()
        authorization = {
            "apiVersion": "delivery.re8ch.com/gitops-rollback-authorization/v1alpha1",
            "sourceOperationId": source_operation["operationId"],
            "sourceSequence": source_receipt["release"]["sequence"],
            "receiptId": candidate["receiptId"],
            "releaseId": candidate["release"]["id"],
            "service": source_plan["service"],
            "environment": source_plan["environment"],
            "clusterRef": candidate["cluster"]["ref"],
            "bindingDigest": candidate["cluster"]["bindingDigest"],
            "bundleReference": candidate["artifact"]["bundleReference"],
            "artifactDigest": candidate["artifact"]["appliedDigest"],
            "payloadDigest": candidate["artifact"]["payloadDigest"],
            "inventoryDigest": candidate["artifact"]["inventoryDigest"],
            "approvalRef": request["approvalRef"],
            "nonce": secrets.token_hex(24),
            "issuedAt": now.isoformat(),
            "expiresAt": (now + dt.timedelta(minutes=10)).isoformat(),
        }
        authorization["authorizationId"] = identifier("rba_", authorization)
        authorization["signature"] = (
            "hmac-sha256:"
            + hmac.new(
                self.rollback_key, canonical(authorization), hashlib.sha256
            ).hexdigest()
        )
        validate(authorization, "gitops-rollback-authorization.schema.json")
        contract_ref, _ = resolve_profile(
            source_plan["service"], source_plan["environment"], PROFILES
        )
        contract = yaml.safe_load(
            safe_repo_path(contract_ref, label="contract").read_text()
        )
        provenance = contract["spec"]["provenance"]
        run_id = self.dispatcher.dispatch(
            provenance["repository"],
            provenance["workflow"],
            {
                "contract": contract_ref,
                "execute": True,
                "rollback_authorization": compact(authorization),
            },
        )
        operation = {
            "apiVersion": "delivery.re8ch.com/gitops-operation/v1alpha1",
            "operationId": identifier(
                "op_",
                {
                    "authorization": authorization["authorizationId"],
                    "key": request["idempotencyKey"],
                },
            ),
            "planId": source_plan["planId"],
            "releaseId": candidate["release"]["id"],
            "target": source_plan["target"],
            "requestedDigest": candidate["artifact"]["appliedDigest"],
            "phase": "queued",
            "action": "rollback",
            "sourceOperationId": source_operation["operationId"],
            "authorizationId": authorization["authorizationId"],
            "github": {
                "repository": provenance["repository"],
                "workflow": provenance["workflow"],
                "ref": "main",
                "runId": run_id,
            },
        }
        validate(operation, "gitops-operation.schema.json")
        self.store.put_operation(operation, request["idempotencyKey"], now)
        return operation

    def status(self, operation_id: str) -> dict:
        operation = self.store.operation(operation_id)
        receipt = self.store.receipt(operation_id)
        if receipt:
            operation.update({"phase": receipt["phase"], "receipt": receipt})
            if receipt.get("functional"):
                operation["functional"] = receipt["functional"]
            return operation
        github = self.dispatcher.status(
            operation["github"]["repository"], str(operation["github"]["runId"])
        )
        operation["phase"] = github.get("phase", "queued")
        operation["nextAction"] = "wait for the target-cluster receipt"
        validate(operation, "gitops-operation.schema.json")
        return operation


def trusted_plan_request(
    service: str, environment: str, repository: str, commit: str
) -> dict:
    return {
        "apiVersion": "delivery.re8ch.com/gitops-plan-request/v1alpha1",
        "service": service,
        "environment": environment,
        "source": {"repository": repository, "commit": commit},
    }
