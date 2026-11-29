#!/usr/bin/env python3
"""Canonicalize target-bound, replay-safe cluster release receipts."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

from unified_bundle import canonical, validate_schema


DISCOVERY_LABEL = "delivery.re8ch.com/accepted-state"
DISCOVERY_VALUE = "true"
OUTBOX_PREFIX = "receipt-outbox."


class ReceiptRejected(ValueError):
    """The observed state is not safe to attribute to this cluster."""


def _validate_source(configmap: dict[str, Any]) -> dict[str, str]:
    metadata = configmap.get("metadata", {})
    if metadata.get("labels", {}).get(DISCOVERY_LABEL) != DISCOVERY_VALUE:
        raise ReceiptRejected("accepted state is missing the exact discovery label")
    source = {key: metadata.get(key) for key in ("namespace", "name", "uid", "resourceVersion")}
    if not all(isinstance(value, str) and value for value in source.values()):
        raise ReceiptRejected("accepted state has incomplete Kubernetes identity")
    return source


def materialize(configmap: dict[str, Any], cluster_ref: str, binding_digest: str) -> dict[str, Any]:
    """Build a receipt using only the accepted-state and redacted result contracts."""
    source = _validate_source(configmap)
    try:
        state = json.loads(configmap["data"]["accepted-state.json"])
        result = json.loads(configmap["data"]["last-result.json"])
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ReceiptRejected("accepted state or result is unavailable") from exc
    validate_schema(state, "release-accepted-state.schema.json")
    validate_schema(result, "release-operation-result.schema.json")
    if state.get("clusterRef") != cluster_ref or state.get("clusterBindingDigest") != binding_digest:
        raise ReceiptRejected("authenticated cluster does not match accepted state")
    if state["releaseId"] != result["releaseId"] or state["lastOperationId"] != result["operationId"]:
        raise ReceiptRejected("accepted state and result identify different operations")
    if state["requestDigest"] != result["requestDigest"] or state["inventoryDigest"] != result["inventoryDigest"]:
        raise ReceiptRejected("accepted state and result digests disagree")

    body = {
        "apiVersion": "delivery.re8ch.com/cluster-receipt/v1alpha1",
        "cluster": {"ref": cluster_ref, "bindingDigest": binding_digest},
        "release": {"id": state["releaseId"], "sequence": state["sequence"],
                    "operationId": result["operationId"]},
        "result": {"outcome": result["outcome"], "health": result["health"],
                   "startedAt": result["startedAt"], "finishedAt": result["finishedAt"]},
        "artifact": {"bundleReference": state["bundleReference"],
                     "requestDigest": result["requestDigest"], "payloadDigest": state["payloadDigest"],
                     "appliedDigest": state["appliedDigest"], "observedDigest": result["observedDigest"],
                     "inventoryDigest": result["inventoryDigest"]},
        "source": source,
        "observedAt": state["updatedAt"],
    }
    receipt_id = "sha256:" + hashlib.sha256(canonical(body)).hexdigest()
    receipt = {**body, "receiptId": receipt_id}
    validate_schema(receipt, "cluster-release-receipt.schema.json")
    return receipt


def outbox_key(operation_id: str) -> str:
    """Return the append-only ConfigMap data key owned by the SSA writer."""
    return f"{OUTBOX_PREFIX}{operation_id}.json"


def outbox_entries(configmap: dict[str, Any], cluster_ref: str,
                   binding_digest: str) -> list[dict[str, Any]]:
    """Read immutable receipt entries without synthesizing cluster writes."""
    _validate_source(configmap)
    receipts = []
    for key, value in configmap.get("data", {}).items():
        if not key.startswith(OUTBOX_PREFIX):
            continue
        try:
            receipt = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ReceiptRejected("outbox entry is invalid JSON") from exc
        validate_schema(receipt, "cluster-release-receipt.schema.json")
        if (receipt["cluster"]["ref"] != cluster_ref
                or receipt["cluster"]["bindingDigest"] != binding_digest):
            raise ReceiptRejected("outbox entry belongs to another authenticated cluster")
        if key != outbox_key(receipt["release"]["operationId"]):
            raise ReceiptRejected("outbox key does not match its operation")
        receipts.append(receipt)
    return sorted(receipts, key=lambda item: (
        item["release"]["id"], item["release"]["sequence"], item["receiptId"]))


def recover(configmaps: Iterable[dict[str, Any]], cluster_ref: str, binding_digest: str,
            acknowledged: set[str] | None = None) -> list[dict[str, Any]]:
    """Relist recovery: reconstruct and order every currently durable pending receipt."""
    acknowledged = acknowledged or set()
    by_id: dict[str, dict[str, Any]] = {}
    for configmap in configmaps:
        receipt = materialize(configmap, cluster_ref, binding_digest)
        if receipt["receiptId"] not in acknowledged:
            previous = by_id.setdefault(receipt["receiptId"], receipt)
            if previous != receipt:
                raise ReceiptRejected("receipt id collision")
    return sorted(by_id.values(), key=lambda item: (item["release"]["id"], item["release"]["sequence"], item["receiptId"]))
