#!/usr/bin/env python3
"""Persist and deliver the immutable Cloud SSA outbox without cluster writes."""
import http.server
import json
import os
import random
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://kubernetes.default.svc"
TOKEN = "/var/run/secrets/receipts/token"
CA = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
QUEUE = Path("/var/lib/receipt-agent")
PREFIX = "receipt-outbox."
LABEL = "delivery.re8ch.com/accepted-state=true"

class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"status":"ok"}\n'
        self.send_response(200 if self.path in {"/healthz", "/readyz"} else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *_args):
        pass

def request(url, *, data=None, headers=None, timeout=70):
    token = Path(TOKEN).read_text().strip()
    merged = {"Authorization": "Bearer " + token, **(headers or {})}
    context = ssl.create_default_context(cafile=CA if url.startswith(API) else None)
    return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=merged),
                                  timeout=timeout, context=context)

def receipts(item):
    if item.get("metadata", {}).get("labels", {}).get("delivery.re8ch.com/accepted-state") != "true":
        return []
    values = []
    for key, raw in item.get("data", {}).items():
        if not key.startswith(PREFIX):
            continue
        value = json.loads(raw)
        if value["cluster"] != {"ref": os.environ["CLUSTER_REF"],
                                "bindingDigest": os.environ["CLUSTER_BINDING_DIGEST"]}:
            raise ValueError("receipt target does not match this agent")
        values.append(value)
    return sorted(values, key=lambda value: (value["release"]["sequence"], value["receiptId"]))

def queue(receipt):
    QUEUE.mkdir(parents=True, exist_ok=True)
    name = receipt["receiptId"].removeprefix("sha256:") + ".json"
    path = QUEUE / name
    encoded = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
    if path.exists():
        if path.read_bytes() != encoded:
            raise ValueError("receipt id collision in local queue")
        return
    temporary = QUEUE / ("." + name + "." + str(os.getpid()))
    with temporary.open("xb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)

def deliver_pending():
    for path in sorted(QUEUE.glob("*.json")):
        receipt = json.loads(path.read_text())
        body = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        with request(os.environ["RECEIPT_INTAKE_URL"], data=body,
                     headers={"Content-Type": "application/json", "Idempotency-Key": receipt["receiptId"]},
                     timeout=30) as response:
            ack = json.load(response)
        if ack.get("receiptId") != receipt["receiptId"] or ack.get("disposition") not in {"accepted", "duplicate"}:
            raise ValueError("invalid cloud acknowledgement")
        path.unlink()

def observe(item):
    for receipt in receipts(item):
        queue(receipt)

def relist(namespace):
    query = urllib.parse.urlencode({"labelSelector": LABEL})
    with request(f"{API}/api/v1/namespaces/{namespace}/configmaps?{query}", timeout=30) as response:
        value = json.load(response)
    for item in value["items"]:
        observe(item)
    deliver_pending()
    return value["metadata"]["resourceVersion"]

def watch(namespace, resource_version):
    query = urllib.parse.urlencode({"labelSelector": LABEL, "watch": "true",
                                    "allowWatchBookmarks": "true", "resourceVersion": resource_version,
                                    "timeoutSeconds": "60"})
    with request(f"{API}/api/v1/namespaces/{namespace}/configmaps?{query}") as response:
        for line in response:
            event = json.loads(line)
            if event["type"] == "ERROR" and event["object"].get("code") == 410:
                return None
            item = event["object"]
            resource_version = item["metadata"]["resourceVersion"]
            if event["type"] in {"ADDED", "MODIFIED"}:
                observe(item)
                deliver_pending()
    return resource_version

def main():
    QUEUE.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=http.server.ThreadingHTTPServer(
        ("0.0.0.0", 8080), Health).serve_forever, daemon=True).start()
    namespace = os.environ["WATCH_NAMESPACE"]
    resource_version = None
    failures = 0
    while True:
        try:
            resource_version = resource_version or relist(namespace)
            resource_version = watch(namespace, resource_version)
            failures = 0
        except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.HTTPError):
            failures += 1
            time.sleep(random.uniform(0, min(60, 2 ** min(failures, 6))))

if __name__ == "__main__":
    main()
