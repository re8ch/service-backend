#!/usr/bin/env python3
"""GitHub bulletin intake and bounded ARC/Cube/OpenSandbox dispatch controller."""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import importlib.util
import json
import logging
import os
import re
import socket
import ssl
import sys
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

LOG = logging.getLogger("agent-federation-controller")
IDENTITY_REST_URL = os.getenv("IDENTITY_REST_URL", "http://supabase-identity-rest.supabase-identity.svc:3000").rstrip("/")
SERVICE_KEY = os.getenv("IDENTITY_SERVICE_KEY", "")
CHANNEL_REF = os.getenv("AGENT_FEDERATION_CHANNEL_REF", "re8ch-github-enterprise")
DISPATCHER_REF = os.getenv("AGENT_FEDERATION_DISPATCHER_REF", "re8ch-federation-dispatcher")
REPOSITORIES = tuple(filter(None, os.getenv("AGENT_FEDERATION_REPOSITORIES", "re8ch/service-backend").split(",")))
INTAKE_LABEL = os.getenv("AGENT_FEDERATION_INTAKE_LABEL", "agent-town")
POLL_SECONDS = max(30, int(os.getenv("AGENT_FEDERATION_POLL_SECONDS", "60")))
WEBHOOK_SECRET = os.getenv("GITHUB_FEDERATION_WEBHOOK_SECRET", "")
COLLABORATION_WEBHOOK_SECRET = os.getenv("GITHUB_COLLABORATION_WEBHOOK_SECRET", "")
ARC_WORKFLOW = os.getenv("AGENT_FEDERATION_ARC_WORKFLOW", "agent-federation-task.yml")
ARC_REF = os.getenv("AGENT_FEDERATION_ARC_REF", "main")
DISPATCH_CONCURRENCY = min(16, max(1, int(os.getenv("AGENT_FEDERATION_DISPATCH_CONCURRENCY", "16"))))
GITHUB_API = "https://api.github.com"
_token_cache: dict[tuple[str, str], tuple[str, float]] = {}
_products = None


def product_worker():
    global _products
    if _products is None:
        spec = importlib.util.spec_from_file_location("agent_product_worker", Path(__file__).with_name("agent_product_worker.py"))
        _products = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_products)
    return _products


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _tlv(data: bytes, offset: int = 0):
    tag, length, used = data[offset], data[offset + 1], 2
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(data[offset + 2:offset + 2 + count], "big")
        used += count
    start = offset + used
    return tag, data[start:start + length], start + length


def _children(sequence: bytes):
    result, offset = [], 0
    while offset < len(sequence):
        tag, value, offset = _tlv(sequence, offset)
        result.append((tag, value))
    return result


def rsa_private_numbers(pem: bytes):
    body = b"".join(line.strip() for line in pem.splitlines() if not line.startswith(b"---"))
    tag, sequence, _ = _tlv(base64.b64decode(body))
    if tag != 0x30:
        raise ValueError("invalid RSA key")
    items = _children(sequence)
    if len(items) >= 3 and items[1][0] == 0x30 and items[2][0] == 0x04:
        tag, sequence, _ = _tlv(items[2][1])
        items = _children(sequence)
    return int.from_bytes(items[1][1], "big"), int.from_bytes(items[3][1], "big")


def app_jwt(app_id: str, private_key: str) -> str:
    if not app_id.isdecimal() or "BEGIN" not in private_key:
        raise RuntimeError("GitHub App is not configured")
    issued = int(time.time())
    header = b64url(b'{"alg":"RS256","typ":"JWT"}')
    payload = b64url(json.dumps({"iat": issued - 30, "exp": issued + 540, "iss": app_id}, separators=(",", ":")).encode())
    signing = f"{header}.{payload}".encode()
    digest = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(signing).digest()
    modulus, private_exponent = rsa_private_numbers(private_key.encode())
    size = (modulus.bit_length() + 7) // 8
    encoded = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    signature = pow(int.from_bytes(encoded, "big"), private_exponent, modulus).to_bytes(size, "big")
    return f"{header}.{payload}.{b64url(signature)}"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("GitHub redirects are forbidden")


def open_json(opener, request, *, empty, timeout=20):
    for attempt in range(3):
        try:
            with opener.open(request, timeout=timeout) as response:
                raw = response.read()
            return json.loads(raw) if raw else empty
        except urllib.error.URLError as exc:
            # DNS failed before any request existed. Other transport retries
            # are safe only for GET; an uncertain HTTP write is never replayed.
            safe = isinstance(exc.reason, socket.gaierror) or (
                request.get_method() == "GET" and isinstance(
                    exc.reason, (TimeoutError, ConnectionError, http.client.HTTPException)))
            if not safe or attempt == 2:
                raise
            time.sleep(.2 * (attempt + 1))
        except (http.client.HTTPException, TimeoutError, ConnectionError, json.JSONDecodeError):
            # Parse only a complete response. Never turn a partial body into a
            # successful observation, and never retry POST on this path.
            if request.get_method() != "GET" or attempt == 2:
                raise
            time.sleep(.2 * (attempt + 1))


def github_json(path: str, token: str, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
    if not path.startswith("/"):
        raise ValueError("GitHub API path must be absolute")
    raw = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    request = urllib.request.Request(GITHUB_API + path, data=raw, method=method, headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "Content-Type": "application/json", "User-Agent": "re8ch-agent-federation",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    return open_json(urllib.request.build_opener(NoRedirect()), request, empty={})


def installation_token(repository: str, purpose: str) -> str:
    if repository not in REPOSITORIES:
        raise PermissionError("repository is not allowlisted")
    key = (repository, purpose)
    cached = _token_cache.get(key)
    if cached and cached[1] > time.time() + 120:
        return cached[0]
    prefix = "GITHUB_COLLABORATION" if purpose == "intake" else "GITHUB_DELIVERY"
    app_id, private_key = os.getenv(prefix + "_APP_ID", ""), os.getenv(prefix + "_PRIVATE_KEY", "")
    jwt = app_jwt(app_id, private_key)
    installation = github_json(f"/repos/{repository}/installation", jwt)
    if str(installation.get("app_id")) != app_id:
        raise RuntimeError("GitHub installation App mismatch")
    permissions = {"metadata": "read", "issues": "read", "pull_requests": "read"}
    if purpose == "delivery":
        permissions = {"metadata": "read", "actions": "write", "contents": "read"}
    result = github_json(f"/app/installations/{installation['id']}/access_tokens", jwt, "POST", {
        "repositories": [repository.split("/", 1)[1]], "permissions": permissions,
    })
    expires = datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00")).timestamp()
    _token_cache[key] = (result["token"], expires)
    return result["token"]


def rpc(name: str, payload: dict[str, Any]) -> Any:
    if not SERVICE_KEY:
        raise RuntimeError("identity service credential is unavailable")
    request = urllib.request.Request(f"{IDENTITY_REST_URL}/rpc/{name}",
        data=json.dumps(payload, separators=(",", ":")).encode(), method="POST",
        headers={"Authorization": f"Bearer {SERVICE_KEY}", "Content-Type": "application/json", "Accept": "application/json"})
    try:
        return open_json(urllib.request.build_opener(urllib.request.ProxyHandler({})), request, empty=None)
    except urllib.error.HTTPError as exc:
        LOG.error("identity RPC %s returned HTTP %s", name, exc.code)
        raise


def kube_request(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT_HTTPS"]
    token = Path("/var/run/secrets/kubernetes.io/serviceaccount/token").read_text().strip()
    request = urllib.request.Request(f"https://{host}:{port}{path}", method=method,
        data=None if body is None else json.dumps(body, separators=(",", ":")).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    context = ssl.create_default_context(cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    with opener.open(request, timeout=20) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def task_ref(repository: str, number: int) -> str:
    return f"github:{repository}:{number}"


def dispatch_github_workflow(repository: str, workflow: str, ref: str, inputs: dict[str, str]) -> None:
    """Dispatch one allowlisted repository workflow as the Delivery App."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.ya?ml", workflow):
        raise ValueError("invalid workflow name")
    token = installation_token(repository, "delivery")
    github_json(f"/repos/{repository}/actions/workflows/{workflow}/dispatches", token, "POST", {
        "ref": ref, "inputs": inputs,
    })


def publish_issue(repository: str, issue: dict[str, Any], event_id: str) -> None:
    labels = [str(item.get("name", "")) for item in issue.get("labels", []) if item.get("name")]
    if INTAKE_LABEL not in labels or issue.get("state") != "open":
        return
    number = int(issue["number"])
    priority = "urgent" if "priority:urgent" in labels else "high" if "priority:high" in labels else "normal"
    rpc("publish_agent_channel_task", {
        "p_channel_ref": CHANNEL_REF, "p_event_id": event_id[:160],
        "p_task_ref": task_ref(repository, number), "p_source_kind": "github-enterprise",
        "p_source_repo": repository, "p_source_number": number, "p_source_url": issue["html_url"],
        "p_title": str(issue["title"])[:240], "p_summary": str(issue.get("body") or "")[:4000],
        "p_priority": priority, "p_labels": labels,
        "p_source_updated_at": issue["updated_at"],
    })


def poll_repository(repository: str) -> None:
    token = installation_token(repository, "intake")
    query = urllib.parse.urlencode({"state": "open", "labels": INTAKE_LABEL, "sort": "updated", "direction": "desc", "per_page": "100"})
    for issue in github_json(f"/repos/{repository}/issues?{query}", token):
        publish_issue(repository, issue, f"poll-{repository}-{issue['number']}-{issue['updated_at']}")


def safe_name(run_ref: str) -> str:
    return "agent-" + hashlib.sha256(run_ref.encode()).hexdigest()[:20]


def dispatch_arc(item: dict[str, Any]) -> str:
    repository = str(item["sourceRepo"])
    dispatch_github_workflow(repository, ARC_WORKFLOW, ARC_REF, {
            "run_ref": item["runRef"], "task_ref": item["taskRef"],
            "agent_ref": item["parentAgentRef"], "source_url": item.get("sourceUrl") or "",
            "task_title": str(item.get("title") or "")[:200],
    })
    return f"github-actions://{repository}/workflow/{ARC_WORKFLOW}/dispatch/{urllib.parse.quote(item['runRef'], safe='')}"


def dispatch_cube(item: dict[str, Any]) -> str:
    name = safe_name(item["runRef"])
    body = {"apiVersion": "mitos.run/v1", "kind": "Sandbox",
        "metadata": {"name": name, "namespace": "mitos-trial", "labels": {
            "agent.re8ch.com/dispatcher": DISPATCHER_REF, "agent.re8ch.com/run-hash": name.removeprefix("agent-")}},
        "spec": {"source": {"poolRef": {"name": "terminal-trial"}}, "lifetime": {"ttl": "2h"}}}
    try:
        kube_request("POST", "/apis/mitos.run/v1/namespaces/mitos-trial/sandboxes", body)
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise
    return f"kubernetes://mitos-trial/sandboxes/{name}"


def dispatch_opensandbox(item: dict[str, Any]) -> str:
    name = safe_name(item["runRef"])
    body = {"apiVersion": "sandbox.opensandbox.io/v1alpha1", "kind": "BatchSandbox",
        "metadata": {"name": name, "namespace": "opensandbox-system", "labels": {
            "agent.re8ch.com/dispatcher": DISPATCHER_REF, "agent.re8ch.com/run-hash": name.removeprefix("agent-")}},
        "spec": {"replicas": 1,
          "expireTime": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
          "template": {"spec": {"restartPolicy": "Never",
            "containers": [{"name": "main", "image": "node:22-bookworm-slim@sha256:d20a7b8b4184bf74fe77499b5460a3d69e582bc733d50287e40c3fe791764851",
                "command": ["/bin/sh", "-ceu", "printf '%s\\n' \"$TASK_ENVELOPE\"; sleep 7200"],
                "env": [{"name": "TASK_ENVELOPE", "value": json.dumps({
                    "runRef": item["runRef"], "taskRef": item["taskRef"], "sourceUrl": item.get("sourceUrl")}, separators=(",", ":"))}],
                "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"cpu": "1", "memory": "1Gi"}},
                "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]}}}}
    try:
        kube_request("POST", "/apis/sandbox.opensandbox.io/v1alpha1/namespaces/opensandbox-system/batchsandboxes", body)
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise
    return f"kubernetes://opensandbox-system/batchsandboxes/{name}"


DISPATCHERS = {"arc-copilot": dispatch_arc, "cube-sandbox": dispatch_cube, "open-sandbox": dispatch_opensandbox}


def observe_arc(item: dict[str, Any]) -> tuple[str, str, list[str]]:
    repository = str(item["sourceRepo"])
    token = installation_token(repository, "delivery")
    runs = github_json(f"/repos/{repository}/actions/runs?event=workflow_dispatch&per_page=50", token).get("workflow_runs", [])
    title = "Agent Federation " + str(item["runRef"])
    run = next((value for value in runs if value.get("display_title") == title), None)
    if run is None:
        return "running", str(item["externalRef"]), [str(item["externalRef"])]
    external = f"github-actions://{repository}/run/{run['id']}"
    evidence = [str(run.get("html_url") or external)]
    if run.get("status") != "completed":
        return "running", external, evidence
    return ("succeeded" if run.get("conclusion") == "success" else "failed"), external, evidence


def observe_kubernetes(item: dict[str, Any]) -> tuple[str, str, list[str]]:
    external = str(item["externalRef"])
    match = re.fullmatch(r"kubernetes://([^/]+)/([^/]+)/([^/]+)", external)
    if not match:
        return "failed", external, ["invalid-kubernetes-external-ref"]
    namespace, plural, name = match.groups()
    if plural == "sandboxes":
        path = f"/apis/mitos.run/v1/namespaces/{namespace}/sandboxes/{name}"
    elif plural == "batchsandboxes":
        path = f"/apis/sandbox.opensandbox.io/v1alpha1/namespaces/{namespace}/batchsandboxes/{name}"
    else:
        return "failed", external, ["unsupported-kubernetes-resource"]
    try:
        resource = kube_request("GET", path)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "expired", external, [external]
        raise
    status = resource.get("status") or {}
    phase = str(status.get("phase") or status.get("state") or "running").lower()
    if phase in {"failed", "error"}:
        return "failed", external, [external]
    if phase in {"succeeded", "completed"}:
        return "succeeded", external, [external]
    return "running", external, [external]


OBSERVERS = {"arc-copilot": observe_arc, "cube-sandbox": observe_kubernetes, "open-sandbox": observe_kubernetes}


def reconcile_dispatch(item: dict[str, Any]) -> None:
    products = product_worker()
    if products.is_hosted(item):
        # Its durable pre-POST intent must never be restored to queued by the
        # legacy exception handler after an unknown GitHub response.
        try:
            products.reconcile_dispatch(types.SimpleNamespace(**globals()), item)
        except Exception:
            LOG.exception("hosted product reconciliation failed for %s", item.get("runRef"))
        return
    token = item["dispatchToken"]
    try:
        if item["state"] == "running":
            observer = OBSERVERS.get(item["executorKind"])
            if observer is None:
                raise RuntimeError("unsupported elastic observer")
            state, external_ref, evidence = observer(item)
        else:
            handler = DISPATCHERS.get(item["executorKind"])
            if handler is None:
                raise RuntimeError("unsupported elastic executor")
            external_ref = handler(item)
            state, evidence = "running", [external_ref]
        if state == item["state"] == "running" and external_ref == item.get("externalRef"):
            return  # Hold the observation lease; let younger queued work advance.
        rpc("update_agent_child_dispatch", {"p_dispatcher_ref": DISPATCHER_REF,
            "p_run_ref": item["runRef"], "p_dispatch_token": token,
            "p_state": state, "p_external_ref": external_ref,
            "p_evidence_refs": evidence})
        LOG.info("reconciled %s through %s to %s", item["runRef"], item["executorKind"], state)
    except Exception:
        LOG.exception("dispatch failed for %s", item.get("runRef"))
        # Leave the bounded lease to expire. Releasing an old failed row here
        # made it win every subsequent batch and starve all younger work.


def dispatch_pending() -> None:
    items = rpc("claim_agent_child_dispatch", {"p_dispatcher_ref": DISPATCHER_REF,
        "p_limit": DISPATCH_CONCURRENCY, "p_lease_seconds": 180}) or []
    if not items:
        return
    with ThreadPoolExecutor(max_workers=DISPATCH_CONCURRENCY, thread_name_prefix="agent-dispatch") as pool:
        list(pool.map(reconcile_dispatch, items))


def release_admin_identity(header: str) -> bool:
    """Validate the original human token at the existing identity authority."""
    if not header.startswith("Bearer ") or len(header) > 16384:
        return False
    token = header.removeprefix("Bearer ")
    try:
        try:
            from native_gitops_auth import ISSUER as NATIVE_ISSUER, claimed_issuer, verify as verify_native
        except ImportError:
            sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "operations/cloud-platform"))
            from native_gitops_auth import ISSUER as NATIVE_ISSUER, claimed_issuer, verify as verify_native
        verify_native(token)
        return True
    except ValueError:
        if claimed_issuer(token) == NATIVE_ISSUER:
            return False  # No cross-realm fallback for a rejected native token.
    try:
        encoded = token.split(".")[1]
        token_claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        audience = token_claims.get("aud", [])
        audiences = {audience} if isinstance(audience, str) else set(audience)
        if os.getenv("OAUTH_AUDIENCE", "re8ch-cloud-platform-tool") not in audiences:
            return False
        request = urllib.request.Request(os.getenv("DEX_USERINFO_URL", "https://auth.re8ch.com/userinfo"),
                                         headers={"Authorization": header, "Accept": "application/json"})
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=5) as response:
            claims = json.load(response)
        return (isinstance(claims.get("sub"), str) and bool(claims["sub"])
                and claims["sub"] == token_claims.get("sub")
                and isinstance(claims.get("groups"), list)
                and os.getenv("ADMIN_GROUP", "re8ch:k8s-admins") in claims["groups"])
    except Exception:
        return False


def release_dispatch_inputs(body):
    if (not isinstance(body, dict) or set(body) != {"repository", "workflow", "ref", "inputs"}
            or body["repository"] != "re8ch/service-backend"
            or body["workflow"] not in {"main-domain-release.yml", "unified-release.yml"} or body["ref"] != "main"):
        raise ValueError("invalid release dispatch authority")
    inputs = body["inputs"]
    unified = body["workflow"] == "unified-release.yml"
    fields = {"contract", "execute", "reuse_digest", "reuse_source_commit",
              "transaction_id", "transaction_digest", "transaction_attempt_id"}
    if not unified:
        fields.add("mode")
    if (not isinstance(inputs, dict) or set(inputs) != fields
            or inputs["execute"] is not True or (not unified and inputs["mode"] != "publish")):
        raise ValueError("invalid release dispatch inputs")
    patterns = {"contract": (r"contracts/releases/api-conformance-runner-projection\.yaml" if unified
                              else r"contracts/releases/main-domain/[a-z0-9][a-z0-9-]*\.yaml"),
                "reuse_digest": r"sha256:[0-9a-f]{64}", "reuse_source_commit": r"[0-9a-f]{40}",
                "transaction_id": r"txn_[0-9a-f]{64}", "transaction_digest": r"sha256:[0-9a-f]{64}",
                "transaction_attempt_id": r"attempt_[0-9a-f]{64}"}
    if any(not isinstance(inputs[key], str) or not re.fullmatch(pattern, inputs[key])
           for key, pattern in patterns.items()):
        raise ValueError("invalid release dispatch binding")
    if inputs["transaction_id"] != "txn_" + inputs["transaction_digest"].removeprefix("sha256:"):
        raise ValueError("release transaction digest mismatch")
    return inputs


def claim_release_dispatch(inputs, authorization):
    """Atomically consume the durable journal reservation before contacting GitHub."""
    origin = "http://re8ch-release-journal.ai-operations.svc.cluster.local:19443"
    path = "/v1/gitops/transactions/" + inputs["transaction_id"]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    def call(method, suffix="", body=None):
        req = urllib.request.Request(origin + path + suffix, method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": authorization, "Content-Type": "application/json"})
        with opener.open(req, timeout=5) as response:
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError("journal response too large")
            return json.loads(raw)
    journal = call("GET")
    immutable = journal["inputs"]
    attempt = journal["attempts"][-1]
    unified = inputs["contract"] == "contracts/releases/api-conformance-runner-projection.yaml"
    expected_contract = ("contracts/releases/api-conformance-runner-projection.yaml" if unified
                         else "contracts/releases/main-domain/" + immutable["releaseId"] + ".yaml")
    if unified and (immutable["releaseId"] != "api-conformance-runner-projection"
            or immutable["clusterRef"] != "re8ch" or immutable.get("namespace") != "api-conformance-runners"
            or immutable["authority"] != "api-conformance"
            or immutable["artifact"]["reference"].rsplit("@", 1)[0] != "oci://ghcr.io/re8ch/service-backend-release/api-conformance-runner-projection"
            or immutable["artifact"]["signer"] != "https://github.com/re8ch/service-backend/.github/workflows/unified-release.yml@refs/heads/main"
            or immutable["artifact"]["issuer"] != "https://token.actions.githubusercontent.com"):
        raise ValueError("sandbox release authority differs")
    if (journal["transactionDigest"] != inputs["transaction_digest"]
            or journal["state"] != "AwaitingApproval" or attempt["id"] != inputs["transaction_attempt_id"]
            or immutable["artifact"]["reference"].rsplit("@", 1)[1] != inputs["reuse_digest"]
            or immutable["artifact"]["sourceCommit"] != inputs["reuse_source_commit"]
            or expected_contract != inputs["contract"]):
        raise ValueError("journal reservation mismatch")
    claimed = call("POST", "/dispatch-claim", {
        "transactionDigest": inputs["transaction_digest"], "attemptId": inputs["transaction_attempt_id"]})
    if claimed != {"claimed": True}:
        raise ValueError("journal dispatch already claimed")


# Installation and immutable organization IDs verified via GitHub's installation API.
ALIGNMENT_TARGETS = {
    191405611: (333648531, "seeisbelieving"),
    191405641: (333648605, "farseer-video"),
    191405597: (333648501, "anycam-app"),
    191405655: (333648641, "garageband-mcp"),
    191405663: (333648667, "jjklive"),
    191405831: (362441360, "expCEO"),
    188595778: (283958313, "re8ch"),
    182334913: (334604670, "8iops"),
    191405772: (334604683, "biziops"),
    191405818: (334604879, "siren-observer"),
    191405627: (333648573, "compocv"),
    191405674: (333648681, "lizhang-ledger"),
    191405741: (333648734, "asymmachine"),
    191405688: (333648710, "motor-muscle-sim"),
    191405585: (333648470, "aesthete-robotics"),
    191405571: (333648312, "anysiteonearth"),
    191405802: (334604858, "pillars-infra"),
    191405792: (334604832, "strata-silica"),
}
ALIGNMENT_EVENTS = {
    "discussion", "discussion_comment", "issue_comment", "issue_dependencies",
    "issue_relates_to", "issues", "label", "milestone", "projects_v2",
    "projects_v2_item", "projects_v2_status_update", "pull_request",
    "pull_request_review", "pull_request_review_comment", "pull_request_review_thread",
    "sub_issues",
}


_recent_dispatches = {}
_dispatch_locks = [threading.Lock() for _ in range(16)]
_dispatch_cache_lock = threading.Lock()


PUSH_ORGS = {
    "seeisbelieving": (333648531, 180346512),
    "farseer-video": (333648605, 180346519),
    "anycam-app": (333648501, 180346508),
    "garageband-mcp": (333648641, 180346522),
    "jjklive": (333648667, 180346523),
    "expCEO": (362441360, 191405847),
    "re8ch": (283958313, 180346345),
    "8iops": (334604670, 180346567),
    "biziops": (334604683, 180346570),
    "siren-observer": (334604879, 180346594),
    "compocv": (333648573, 180346517),
    "lizhang-ledger": (333648681, 180346529),
    "asymmachine": (333648734, 180346553),
    "motor-muscle-sim": (333648710, 180346538),
    "aesthete-robotics": (333648470, 180346504),
    "anysiteonearth": (333648312, 180346496),
    "pillars-infra": (334604858, 180346588), "strata-silica": (334604832, 180346579)}
PUSH_URL = "https://api.re8ch.com/hooks/agent-federation/push"


def push_key(org, rid):
    if not COLLABORATION_WEBHOOK_SECRET or org not in PUSH_ORGS or type(rid) is not int or rid < 1:
        raise ValueError("invalid repository")
    return hmac.new(COLLABORATION_WEBHOOK_SECRET.encode(), f"push/v1/{org}/{rid}".encode(),
                    hashlib.sha256).hexdigest()


def sync_push_hooks(org):
    owner_id, installation = PUSH_ORGS[org]
    app = os.environ["GITHUB_GOVERNANCE_APP_ID"]
    if app != "5684168":
        raise PermissionError
    jwt = app_jwt(app, os.environ["GITHUB_GOVERNANCE_PRIVATE_KEY"])
    token = github_json(f"/app/installations/{installation}/access_tokens", jwt, "POST",
                        {"permissions": {"metadata": "read", "repository_hooks": "write"}})["token"]
    page = 1
    while True:
        repos = github_json(f"/installation/repositories?per_page=100&page={page}", token)["repositories"]
        for repo in repos:
            if repo.get("archived") or repo.get("disabled") or repo["owner"]["id"] != owner_id:
                continue
            rid = repo["id"]
            path = f"/repos/{org}/{repo['name']}/hooks"
            try:
                hooks = github_json(path + "?per_page=100", token)
                current = next((h for h in hooks if h["config"].get("url") == PUSH_URL), None)
                config = {"url": PUSH_URL, "content_type": "json", "insecure_ssl": "0",
                          "secret": push_key(org, rid)}
                if current and current["active"] and current["events"] == ["push"] and current["config"].get("secret"):
                    continue
                endpoint = path + "/" + str(current["id"]) if current else path
                github_json(endpoint, token, "PATCH" if current else "POST",
                            {"name": "web", "active": True, "events": ["push"], "config": config})
            except Exception as exc:
                LOG.error("push hook sync failed %s %s %s", org, rid, getattr(exc, "code", type(exc).__name__))
        if len(repos) < 100:
            break
        page += 1


def push_loop():
    while True:
        for org in PUSH_ORGS:
            try:
                sync_push_hooks(org)
            except Exception as exc:
                LOG.error("push sync failed %s %s", org, getattr(exc, "code", type(exc).__name__))
        time.sleep(900)


def event_topic(value):
    text = str(value or "").splitlines()
    line = text[0] if text else ""
    if re.search(r"(?i)https?://|@|password|secret|token|[a-z0-9_-]{32,}|[=]", line):
        return ""
    return re.sub(r"[^\w .:/#-]", " ", line[:150])


def push_route(payload):
    repo = payload.get("repository") or {}
    owner = repo.get("owner") or {}
    org, rid = owner.get("login"), repo.get("id")
    name, sha, ref = repo.get("name", ""), payload.get("after", ""), payload.get("ref", "")
    if (org not in PUSH_ORGS or owner.get("id") != PUSH_ORGS[org][0] or
            not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name) or repo.get("full_name") != f"{org}/{name}" or
            not re.fullmatch("[a-f0-9]{40}", sha) or not ref.startswith(("refs/heads/", "refs/tags/")) or
            (payload.get("sender") or {}).get("login") == "re8ch-enterprise-collaboration[bot]"):
        return None
    summary = (payload.get("head_commit") or {}).get("message", "").split("\n")[0][:160]
    evidence = {"repo": name, "kind": "commit", "sha": sha, "action": "deleted" if payload.get("deleted") else "pushed",
                "default": ref == "refs/heads/" + repo.get("default_branch", ""), "title": event_topic(summary)}
    key = json.dumps([org, rid, ref, payload.get("before"), sha])
    return dict(product=org, event="push", repo_id=str(rid), number="0",
                receipt=hashlib.sha256(key.encode()).hexdigest(), evidence=json.dumps(evidence, ensure_ascii=False))


def dispatch_alignment(inputs):
    receipt = inputs["receipt"]
    with _dispatch_locks[int(receipt[0], 16)]:
        with _dispatch_cache_lock:
            if _recent_dispatches.get(receipt, 0) > time.monotonic():
                return
        dispatch_github_workflow("re8ch/service-backend", "product-alignment.yml", "main", inputs)
        with _dispatch_cache_lock:
            _recent_dispatches.pop(receipt, None)
            _recent_dispatches[receipt] = time.monotonic() + 3600
            if len(_recent_dispatches) > 4096:
                del _recent_dispatches[next(iter(_recent_dispatches))]


def alignment_route(event, payload, raw):
    """Pass only stable identifiers from an authenticated collaboration delivery."""
    target = ALIGNMENT_TARGETS.get((payload.get("installation") or {}).get("id"))
    sender = payload.get("sender") or {}
    if not target or event not in ALIGNMENT_EVENTS or sender.get("type") != "User":
        return None
    org_id, product = target
    org = payload.get("organization") or {}
    if org.get("id") != org_id or org.get("login") != product:
        return None
    repo = payload.get("repository") or {}
    if not repo and not event.startswith("projects_v2"):
        return None
    if repo and ((repo.get("owner") or {}).get("id") != org_id or
                 not repo.get("full_name", "").startswith(product + "/")):
        return None
    # Public contributors cannot spend workspace credits. Only the verified
    # owner or GitHub-attributed organization members can wake a coordinator.
    primary = next((payload[k] for k in ("comment", "review", "issue", "discussion", "pull_request")
                    if isinstance(payload.get(k), dict)), {})
    if sender.get("id") != 61690719 and not (
        primary.get("author_association") in {"MEMBER", "OWNER"} and
        (primary.get("user") or {}).get("id") == sender.get("id") and sender.get("id")
    ):
        return None
    # The paired status_changed delivery has a different payload from opened
    # or closed. Preserve independent status edits on already-open issues.
    issue = payload.get("issue") or {}
    if event == "issues" and payload.get("action") == "status_changed" and issue.get("updated_at"):
        if issue["updated_at"] in (issue.get("created_at"), issue.get("closed_at")):
            return None
    entity = next((payload[k] for k in ("issue", "discussion", "pull_request", "projects_v2")
                   if isinstance(payload.get(k), dict)), {})
    number = entity.get("number", 0)
    repo_id = repo.get("id", 0)
    if not all(type(v) is int and v >= 0 for v in (number, repo_id)):
        return None
    result = {"product": product, "event": event, "repo_id": str(repo_id),
              "number": str(number), "receipt": hashlib.sha256(raw).hexdigest()}
    # Forward identifiers and a bounded topic, never full bodies. Issue comments can target PRs.
    kind = ("pull" if "pull_request" in issue or payload.get("pull_request") else
            "issues" if issue else "discussions" if payload.get("discussion") else "project")
    source = repo.get("full_name", "").split("/")[-1]
    if source and not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", source):
        return None
    action = payload.get("action", "")
    refs = set()
    for obj in (entity, payload.get("comment"), payload.get("review")):
        if not isinstance(obj, dict):
            continue
        for match in re.finditer(
                r"(?<![\w./-])(?:https://github\.com/)?" + re.escape(product) +
                r"/product-prd(?:/issues/|#)([1-9][0-9]{0,8})\b", str(obj.get("body") or "")[:65536], re.I):
            refs.add(int(match.group(1)))
    result["evidence"] = json.dumps({
        "repo": source, "kind": kind, "title": event_topic(entity.get("title")), "action": action if isinstance(action, str) and
        re.fullmatch("[a-z_]{1,48}", action) else "",
        "merged": kind == "pull" and entity.get("merged") is True,
        "hub_refs": sorted(refs)[:5], "joint_ready": True,
    }, separators=(",", ":"))
    return result


class WebhookHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/alignment/"):
            from alignment_mcp import serve
            return serve(self, github_json, app_jwt, dispatch_alignment)
        if self.path == "/healthz":
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok\n")
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path.startswith("/alignment/"):
            from alignment_mcp import serve
            return serve(self, github_json, app_jwt, dispatch_alignment)
        if self.path == "/v1/releases/dispatch":
            return self.release_dispatch()
        if self.path == "/hooks/push":
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 25 * 1024 * 1024:
                    return self.send_error(413)
                raw = self.rfile.read(size)
                payload = json.loads(raw)
                repo = payload["repository"]
                key = push_key(repo["owner"]["login"], repo["id"])
                expected = "sha256=" + hmac.new(key.encode(), raw, hashlib.sha256).hexdigest()
                if not hmac.compare_digest(expected, self.headers.get("X-Hub-Signature-256", "")):
                    return self.send_error(401)
                if self.headers.get("X-GitHub-Event") == "push" and os.getenv("ALIGNMENT_DISPATCH") == "enabled":
                    inputs = push_route(payload)
                    if inputs:
                        dispatch_alignment(inputs)
            except (KeyError, TypeError, ValueError, AttributeError):
                return self.send_error(400)
            except Exception:
                return self.send_error(503)
            self.send_response(202)
            self.end_headers()
            return
        secrets = {
            "/hooks/github": WEBHOOK_SECRET,
            "/hooks/github-app": COLLABORATION_WEBHOOK_SECRET,
        }
        if self.path not in secrets:
            self.send_error(404); return
        secret = secrets[self.path]
        if not secret:
            self.send_error(503); return
        length = min(int(self.headers.get("Content-Length", "0")), 1024 * 1024)
        raw = self.rfile.read(length)
        expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, self.headers.get("X-Hub-Signature-256", "")):
            self.send_error(401); return
        event = self.headers.get("X-GitHub-Event", "")
        delivery = self.headers.get("X-GitHub-Delivery", "")
        payload = json.loads(raw)
        repository = str((payload.get("repository") or {}).get("full_name") or "")
        issue = payload.get("issue") or payload.get("pull_request")
        eligible_delivery = (self.path == "/hooks/github"
                             or isinstance(payload.get("installation"), dict))
        if eligible_delivery and event in {"issues", "pull_request"} and repository in REPOSITORIES and isinstance(issue, dict):
            publish_issue(repository, issue, "webhook-" + delivery)
        if (eligible_delivery and event in {"issues", "pull_request", "discussion", "discussion_comment"}
                and repository in product_worker().REPOSITORIES):
            product_worker().WAKE.set()
        if self.path == "/hooks/github-app" and os.getenv("ALIGNMENT_DISPATCH") == "enabled":
            inputs = alignment_route(event, payload, raw)
            if inputs:
                try:
                    dispatch_alignment(inputs)
                except Exception:
                    LOG.error("Alignment dispatch failed for %s", inputs["receipt"])
                    self.send_error(503)
                    return
        self.send_response(202); self.end_headers()

    def release_dispatch(self):
        def reply(status, payload):
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        if not release_admin_identity(self.headers.get("Authorization", "")):
            return reply(403, {"error": "release_dispatch_unauthorized"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                return reply(413, {"error": "release_dispatch_body_size"})
            body = json.loads(self.rfile.read(length))
            inputs = release_dispatch_inputs(body)
        except (ValueError, TypeError):
            return reply(400, {"error": "release_dispatch_invalid_request"})
        try:
            claim_release_dispatch(inputs, self.headers.get("Authorization", ""))
            dispatch_github_workflow("re8ch/service-backend", body["workflow"], "main", inputs)
        except Exception:
            # A lost GitHub response may already have dispatched. Never retry here.
            return reply(503, {"error": "release_dispatch_outcome_unknown"})
        return reply(202, {"dispatchRef": "github-workflow-dispatch:" + inputs["transaction_attempt_id"]})

    def log_message(self, fmt, *args):
        LOG.info("webhook " + fmt, *args)


def controller_loop() -> None:
    while True:
        started = time.monotonic()
        for repository in REPOSITORIES:
            try:
                poll_repository(repository)
            except Exception:
                LOG.exception("GitHub intake polling failed for %s", repository)
        try:
            for _ in range(4):
                dispatch_pending()
        except Exception:
            LOG.exception("dispatch reconciliation failed")
        time.sleep(max(1, POLL_SECONDS - (time.monotonic() - started)))


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    if os.getenv("PUSH_HOOK_SYNC") == "enabled":
        return push_loop()
    threading.Thread(target=product_worker().loop, args=(types.SimpleNamespace(**globals()),), daemon=True).start()
    threading.Thread(target=controller_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8080"))), WebhookHandler)
    LOG.info("agent federation controller ready for %s", ",".join(REPOSITORIES))
    server.serve_forever()


if __name__ == "__main__":
    main()
