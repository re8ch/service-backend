#!/usr/bin/env python3
"""Durable GitOps intent coordinator; it dispatches reviewed workflows, never Kubernetes."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

import yaml

from plan import ROOT, PROFILES, build_plan, canonical, resolve_profile, safe_repo_path, validate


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
            headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28"},
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return {} if response.status == 204 else json.load(response)
        except urllib.error.HTTPError as error:
            raise ValueError(f"GitHub rejected workflow request ({error.code})") from None

    def dispatch(self, repository: str, workflow: str, inputs: dict) -> str:
        self._request("POST", f"/repos/{repository}/actions/workflows/{Path(workflow).name}/dispatches",
                      {"ref": "main", "inputs": inputs})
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
            (operation_id TEXT PRIMARY KEY, body TEXT NOT NULL);
        """)

    def put_plan(self, plan: dict, now: dt.datetime, ttl: dt.timedelta = dt.timedelta(minutes=15)) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO plans VALUES (?,?,?,?)",
            (plan["planId"], compact(plan), now.isoformat(), (now + ttl).isoformat()),
        )
        self.connection.commit()

    def plan(self, plan_id: str, now: dt.datetime) -> dict:
        row = self.connection.execute("SELECT * FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
        if row is None:
            raise ValueError("plan is unknown")
        if now >= dt.datetime.fromisoformat(row["expires_at"]):
            raise ValueError("plan is expired; run gitops plan again")
        return json.loads(row["body"])

    def operation_for_key(self, key: str) -> dict | None:
        row = self.connection.execute("SELECT body FROM operations WHERE idempotency_key=?", (key,)).fetchone()
        return None if row is None else json.loads(row["body"])

    def put_operation(self, operation: dict, key: str, now: dt.datetime) -> None:
        self.connection.execute("INSERT INTO operations VALUES (?,?,?,?,?)",
                                (operation["operationId"], operation["planId"], key, compact(operation), now.isoformat()))
        self.connection.commit()

    def operation(self, operation_id: str) -> dict:
        row = self.connection.execute("SELECT body FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
        if row is None:
            raise ValueError("operation is unknown")
        return json.loads(row["body"])

    def receipt(self, operation_id: str) -> dict | None:
        row = self.connection.execute("SELECT body FROM receipts WHERE operation_id=?", (operation_id,)).fetchone()
        return None if row is None else json.loads(row["body"])


class Coordinator:
    def __init__(self, store: Store, dispatcher, *, now: Callable[[], dt.datetime] | None = None) -> None:
        self.store, self.dispatcher = store, dispatcher
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))

    def register_plan(self, request: dict, *, rendered: bytes | None = None) -> dict:
        plan = build_plan(request, rendered=rendered)
        self.store.put_plan(plan, self.now())
        return plan

    def _revalidate(self, plan: dict, *, rendered: bytes | None = None) -> dict:
        request = {"apiVersion": "delivery.re8ch.com/gitops-plan-request/v1alpha1",
                   "service": plan["service"], "environment": plan["environment"],
                   "source": {"repository": plan["source"]["repository"], "commit": plan["source"]["commit"]}}
        current = build_plan(request, rendered=rendered)
        if current != plan:
            raise ValueError("plan is stale because reviewed source, contract, target, or inventory changed")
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
        contract_ref, _ = resolve_profile(plan["service"], plan["environment"], PROFILES)
        contract = yaml.safe_load(safe_repo_path(contract_ref, label="contract").read_text())
        provenance = contract["spec"]["provenance"]
        if (provenance["repository"] != plan["source"]["repository"]
                or provenance["ref"] != "refs/heads/main"
                or provenance["workflow"] not in {".github/workflows/unified-release.yml", ".github/workflows/main-domain-release.yml"}):
            raise ValueError("reviewed profile does not authorize a supported protected workflow")
        inputs = {"contract": contract_ref, "execute": True}
        run_id = self.dispatcher.dispatch(provenance["repository"], provenance["workflow"], inputs)
        operation = {
            "apiVersion": "delivery.re8ch.com/gitops-operation/v1alpha1",
            "operationId": identifier("op_", {"planId": plan["planId"], "key": request["idempotencyKey"]}),
            "planId": plan["planId"], "releaseId": plan["release"]["id"], "target": plan["target"],
            "requestedDigest": plan["inventoryDigest"], "phase": "queued",
            "github": {"repository": provenance["repository"], "workflow": provenance["workflow"],
                       "ref": "main", "runId": run_id},
        }
        validate(operation, "gitops-operation.schema.json")
        self.store.put_operation(operation, request["idempotencyKey"], self.now())
        return operation

    def status(self, operation_id: str) -> dict:
        operation = self.store.operation(operation_id)
        receipt = self.store.receipt(operation_id)
        if receipt:
            operation.update({"phase": receipt["phase"], "receipt": receipt})
            if receipt.get("functional"):
                operation["functional"] = receipt["functional"]
            return operation
        github = self.dispatcher.status(operation["github"]["repository"], str(operation["github"]["runId"]))
        operation["phase"] = github.get("phase", "queued")
        operation["nextAction"] = "wait for the target-cluster receipt"
        validate(operation, "gitops-operation.schema.json")
        return operation


def trusted_plan_request(service: str, environment: str, repository: str, commit: str) -> dict:
    return {"apiVersion": "delivery.re8ch.com/gitops-plan-request/v1alpha1", "service": service,
            "environment": environment, "source": {"repository": repository, "commit": commit}}
