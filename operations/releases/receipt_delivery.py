#!/usr/bin/env python3
"""Outbound-only receipt queue and bounded cloud intake primitives."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable

from cluster_receipt import ReceiptRejected, outbox_entries
from unified_bundle import canonical, validate_schema


class IntakeRejected(ValueError):
    """The cloud cannot attribute a receipt to the authenticated cluster."""


class DurableQueue:
    """Crash-safe local queue; acknowledgement is the only deletion authority."""

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def enqueue(self, receipt: dict[str, Any]) -> None:
        validate_schema(receipt, "cluster-release-receipt.schema.json")
        path = self.root / (receipt["receiptId"].removeprefix("sha256:") + ".json")
        encoded = canonical(receipt)
        if path.exists():
            if path.read_bytes() != encoded:
                raise ReceiptRejected("queued receipt id collision")
            return
        descriptor, temporary = tempfile.mkstemp(dir=self.root, prefix=".receipt-")
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def pending(self) -> list[dict[str, Any]]:
        receipts = [json.loads(path.read_text()) for path in self.root.glob("*.json")]
        for receipt in receipts:
            validate_schema(receipt, "cluster-release-receipt.schema.json")
        return sorted(receipts, key=lambda item: (
            item["release"]["id"], item["release"]["sequence"], item["receiptId"]))

    def acknowledge(self, ack: dict[str, Any]) -> None:
        validate_schema(ack, "cluster-receipt-ack.schema.json")
        path = self.root / (ack["receiptId"].removeprefix("sha256:") + ".json")
        path.unlink(missing_ok=True)


class ReceiptAgent:
    """Relist/replay coordinator. Kubernetes and HTTP transports are injected."""

    def __init__(self, cluster_ref: str, binding_digest: str, queue: DurableQueue,
                 sender: Callable[[dict[str, Any]], dict[str, Any]]):
        self.cluster_ref = cluster_ref
        self.binding_digest = binding_digest
        self.queue = queue
        self.sender = sender

    def observe(self, configmaps: Iterable[dict[str, Any]]) -> int:
        count = 0
        for configmap in configmaps:
            for receipt in outbox_entries(configmap, self.cluster_ref, self.binding_digest):
                self.queue.enqueue(receipt)
                count += 1
        return count

    def deliver(self) -> int:
        delivered = 0
        for receipt in self.queue.pending():
            ack = self.sender(receipt)
            validate_schema(ack, "cluster-receipt-ack.schema.json")
            if ack["receiptId"] != receipt["receiptId"]:
                raise ReceiptRejected("cloud acknowledged another receipt")
            self.queue.acknowledge(ack)
            delivered += 1
        return delivered

    def recover(self, list_call: Callable[[], tuple[list[dict[str, Any]], str]],
                watch_call: Callable[[str], Iterable[dict[str, Any]]]) -> str:
        """Relist on HTTP 410; ordinary termination resumes from last RV."""
        items, resource_version = list_call()
        self.observe(items)
        self.deliver()
        while True:
            try:
                events = watch_call(resource_version)
                for event in events:
                    if event.get("type") == "BOOKMARK":
                        resource_version = event["object"]["metadata"]["resourceVersion"]
                    elif event.get("type") in {"ADDED", "MODIFIED"}:
                        obj = event["object"]
                        self.observe([obj])
                        resource_version = obj["metadata"]["resourceVersion"]
                        self.deliver()
                return resource_version
            except Gone:
                items, resource_version = list_call()
                self.observe(items)
                self.deliver()


class Gone(RuntimeError):
    """Kubernetes resourceVersion is no longer available (HTTP 410)."""


class CloudIntake:
    """Persistent idempotent intake after an external OIDC/mTLS verifier."""

    def __init__(self, database: Path, bindings: dict[str, dict[str, str]],
                 now: Callable[[], dt.datetime] | None = None):
        self.database = database
        self.bindings = bindings
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        with sqlite3.connect(database) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS receipts (receipt_id TEXT PRIMARY KEY, body_digest TEXT NOT NULL, cluster_ref TEXT NOT NULL, release_id TEXT NOT NULL, sequence INTEGER NOT NULL, accepted_at TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS projection (cluster_ref TEXT NOT NULL, release_id TEXT NOT NULL, sequence INTEGER NOT NULL, receipt_id TEXT NOT NULL, PRIMARY KEY(cluster_ref, release_id))")

    def accept(self, receipt: dict[str, Any], identity: dict[str, str]) -> dict[str, Any]:
        """Accept only identity claims already verified by the cloud auth layer."""
        validate_schema(receipt, "cluster-release-receipt.schema.json")
        cluster = receipt["cluster"]
        registered = self.bindings.get(identity.get("subject", ""))
        if not registered or identity.get("audience") != "https://receipts.tools.re8ch.com/v1/intake":
            raise IntakeRejected("unregistered receipt identity")
        if (registered.get("clusterRef") != cluster["ref"]
                or registered.get("bindingDigest") != cluster["bindingDigest"]):
            raise IntakeRejected("authenticated identity does not match receipt target")
        body_digest = hashlib.sha256(canonical(receipt)).hexdigest()
        accepted_at = self.now().isoformat()
        release = receipt["release"]
        with sqlite3.connect(self.database) as connection:
            row = connection.execute(
                "SELECT body_digest FROM receipts WHERE receipt_id=?", (receipt["receiptId"],)).fetchone()
            if row and row[0] != body_digest:
                raise IntakeRejected("receipt id collision")
            disposition = "duplicate" if row else "accepted"
            if not row:
                connection.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?)", (
                    receipt["receiptId"], body_digest, cluster["ref"], release["id"],
                    release["sequence"], accepted_at))
            current = connection.execute(
                "SELECT sequence FROM projection WHERE cluster_ref=? AND release_id=?",
                (cluster["ref"], release["id"])).fetchone()
            if not current or release["sequence"] > current[0]:
                connection.execute("INSERT OR REPLACE INTO projection VALUES (?,?,?,?)", (
                    cluster["ref"], release["id"], release["sequence"], receipt["receiptId"]))
            cloud_sequence = connection.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
        ack = {"apiVersion": "delivery.re8ch.com/cluster-receipt-ack/v1alpha1",
               "receiptId": receipt["receiptId"], "disposition": disposition,
               "acceptedAt": accepted_at, "cloudSequence": cloud_sequence}
        validate_schema(ack, "cluster-receipt-ack.schema.json")
        return ack
