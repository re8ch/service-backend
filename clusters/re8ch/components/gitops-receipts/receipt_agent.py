#!/usr/bin/env python3
"""Relist/watch immutable Cloud SSA receipt outbox entries and POST them outbound."""
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request


API = "https://kubernetes.default.svc"
TOKEN = "/var/run/secrets/receipts/token"
CA = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
PREFIX = "receipt-outbox."
LABEL = "delivery.re8ch.com/accepted-state=true"


def request(url, *, data=None, token_path=TOKEN, headers=None, timeout=70):
    token = open(token_path).read().strip()
    merged = {"Authorization": "Bearer " + token, **(headers or {})}
    return urllib.request.urlopen(
        urllib.request.Request(url, data=data, headers=merged),
        timeout=timeout, context=ssl.create_default_context(cafile=CA if url.startswith(API) else None))


def receipts(item):
    labels = item.get("metadata", {}).get("labels", {})
    if labels.get("delivery.re8ch.com/accepted-state") != "true":
        return []
    values = []
    for key, raw in item.get("data", {}).items():
        if key.startswith(PREFIX):
            value = json.loads(raw)
            if value["cluster"] != {"ref": os.environ["CLUSTER_REF"],
                                    "bindingDigest": os.environ["CLUSTER_BINDING_DIGEST"]}:
                raise ValueError("receipt target does not match this agent")
            values.append(value)
    return sorted(values, key=lambda value: (value["release"]["sequence"], value["receiptId"]))


def deliver(receipt):
    body = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    with request(os.environ["RECEIPT_INTAKE_URL"], data=body,
                 headers={"Content-Type": "application/json",
                          "Idempotency-Key": receipt["receiptId"]}, timeout=30) as response:
        ack = json.load(response)
    if ack.get("receiptId") != receipt["receiptId"] or ack.get("disposition") not in {"accepted", "duplicate"}:
        raise ValueError("invalid cloud acknowledgement")


def relist(namespace):
    query = urllib.parse.urlencode({"labelSelector": LABEL})
    url = f"{API}/api/v1/namespaces/{namespace}/configmaps?{query}"
    with request(url, timeout=30) as response:
        value = json.load(response)
    for item in value["items"]:
        for receipt in receipts(item):
            deliver(receipt)
    return value["metadata"]["resourceVersion"]


def watch(namespace, resource_version):
    query = urllib.parse.urlencode({"labelSelector": LABEL, "watch": "true",
                                    "allowWatchBookmarks": "true",
                                    "resourceVersion": resource_version,
                                    "timeoutSeconds": "60"})
    url = f"{API}/api/v1/namespaces/{namespace}/configmaps?{query}"
    with request(url) as response:
        for line in response:
            event = json.loads(line)
            if event["type"] == "ERROR" and event["object"].get("code") == 410:
                return None
            item = event["object"]
            resource_version = item["metadata"]["resourceVersion"]
            if event["type"] in {"ADDED", "MODIFIED"}:
                for receipt in receipts(item):
                    deliver(receipt)
    return resource_version


def main():
    namespace = os.environ["WATCH_NAMESPACE"]
    resource_version = None
    while True:
        try:
            resource_version = resource_version or relist(namespace)
            resource_version = watch(namespace, resource_version)
        except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.HTTPError):
            time.sleep(5)


if __name__ == "__main__":
    main()
