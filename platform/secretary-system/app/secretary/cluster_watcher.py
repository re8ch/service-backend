from __future__ import annotations

import hashlib
import hmac
import json
import os
import ssl
import socket
import time
import urllib.error
import urllib.request
from typing import Any

from .model import utc_now


TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
CA_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"


def request_json(url: str, *, token: str | None = None, body: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if raw is not None:
        timestamp = str(int(time.time()))
        signature = hmac.new(os.environ["SECRETARY_WEBHOOK_SECRET"].encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        headers.update({"Content-Type": "application/json", "X-Secretary-Timestamp": timestamp, "X-Secretary-Signature": signature})
    context = ssl.create_default_context(cafile=CA_PATH) if url.startswith("https://kubernetes") else None
    request = urllib.request.Request(url, data=raw, method="POST" if raw is not None else "GET", headers=headers)
    with urllib.request.urlopen(request, timeout=15, context=context) as response:
        return json.loads(response.read() or b"{}")


def observe(service: str, transition: str, severity: str, description: str, failure_domain: str, *, recovered: bool = False) -> None:
    fingerprint = hashlib.sha256(f"{service}:{transition}".encode()).hexdigest()
    payload = {
        "interaction_id": f"cluster-health:{fingerprint[:24]}",
        "native_type": "cluster.health", "native_status": "recovered" if recovered else "failed", "relation": "health_observed",
        "source": {"kind": "observer", "id": "secretary-cluster-watcher", "runtime_id": "kubernetes"},
        "target": {"kind": "service", "id": service, "runtime_id": "kubernetes"},
        "runtime": {"kind": "runtime", "id": "kubernetes"},
        "observed_at": utc_now(), "authority": "tool_observation",
        "evidence": {
            "strength": "supporting", "failure_domain": failure_domain,
            "method": "kubernetes-api-or-public-probe", "confidence": 0.8,
            "artifact_ref": f"kubernetes:{service}:{transition}",
        },
        "idempotency_key": f"cluster-health:{fingerprint}" + (":recovered" if recovered else ""),
        "metadata": {"severity": severity, "summary": description},
    }
    request_json(os.environ.get("SECRETARY_API_URL", "http://secretary-api/v1/observations"), body=payload)


def observe_nodes() -> None:
    token = open(TOKEN_PATH, encoding="utf-8").read().strip()
    api = request_json("https://kubernetes.default.svc/api/v1/nodes", token=token)
    for node in api.get("items", []):
        ready = next((condition for condition in node.get("status", {}).get("conditions", []) if condition.get("type") == "Ready"), {})
        if ready.get("status") != "True":
            name = node["metadata"]["name"]
            transition = ready.get("lastTransitionTime") or node["metadata"].get("resourceVersion", "unknown")
            observe(f"node/{name}", transition, "info", f"Kubernetes node {name} is {ready.get('status', 'Unknown')}: {ready.get('reason', 'unknown')}", f"node-{name}")


def probe_ok(probe):
    request = urllib.request.Request(probe["url"], headers={"User-Agent": "Siren/1.0 (service health)", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=probe.get("timeout_seconds", 8)) as response:
        if not 200 <= response.status < 300:
            return False
        kind = probe.get("contract")
        if not kind:
            return True
        doc = json.load(response)
        if kind == "alerts":
            return doc.get("evidenceClass") == "live-anonymized" and any(
                s["labels"]["alertname"].endswith("Watchdog") and
                any(0 <= time.time() - t < 600 and v > 0 for t, v in s["values"])
                for s in doc["series"])
        if kind == "registry":
            return doc.get("status") == "healthy"
        if kind == "openid":
            return all(str(doc.get(k, "")).startswith("https://") for k in ("issuer", "jwks_uri", "authorization_endpoint"))
        if kind == "triage":
            return doc.get("evidenceClass") == "live-anonymized" and doc.get("view") == "triage"
        return False


def sample(state, name, ok, threshold=3):
    row = state.setdefault(name, {"bad": 0, "good": 0, "start": None})
    row["bad"] = 0 if ok else row["bad"] + 1
    row["good"] = row["good"] + 1 if ok else 0
    if row["bad"] >= threshold and not row["start"]:
        start = row.setdefault("pending", utc_now())
        observe("probe/" + name, start, "info", name + " failed consecutive checks", "probe-" + name)
        row["start"] = start
    if ok:
        row.pop("pending", None)
    if row["good"] >= 2 and row["start"]:
        observe("probe/" + name, row["start"], "info", name + " recovered on two checks", "probe-" + name, recovered=True)
        row["start"] = None


def observe_public_probes(state):
    for probe in json.loads(os.environ.get("SECRETARY_PUBLIC_PROBES_JSON", "[]")):
        try:
            ok = probe_ok(probe)
        except Exception:
            ok = False
        sample(state, probe["name"], ok, int(probe.get("failure_threshold", 3)))


def observe_peers(state):
    host = os.environ.get("SECRETARY_ALERTMANAGER_HEADLESS")
    if not host:
        return
    try:
        peers = sorted({r[4][0] for r in socket.getaddrinfo(host, 9093, socket.AF_INET)})
    except OSError:
        peers = []
    sample(state, "peer-redundancy", len(peers) >= 2)
    healthy = 0
    for ip in peers:
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                    f"http://{ip}:9093/-/ready", timeout=3) as response:
                healthy += response.status == 200
        except OSError:
            pass
    sample(state, "peer-path", bool(peers) and healthy == len(peers))
    print(f"alertmanager ready paths {healthy}/{len(peers)}", flush=True)


def main() -> None:
    state = {}
    while True:
        for check in (observe_nodes, lambda: observe_public_probes(state), lambda: observe_peers(state)):
            try:
                check()
            except Exception as exc:
                print(f"cluster watcher cycle failed: {type(exc).__name__}", flush=True)
        time.sleep(int(os.environ.get("SECRETARY_WATCH_INTERVAL_SECONDS", "30")))


if __name__ == "__main__":
    main()
