#!/usr/bin/env python3
"""GitOps target scheduler, discovery notifier, and repository result publisher."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import ssl
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

from contract import ContractError, validate_target, FAILURE_CLASSES, failure_class, project_failure_receipt
from delivery import authority, publication_target, project_report, failed_report, delivery_record

GROUP = "conformance.re8ch.com"
VERSION = "v1alpha1"
NAMESPACE = os.getenv("POD_NAMESPACE", "api-conformance-system")
RUNNER_NAMESPACE = os.getenv("RUNNER_NAMESPACE", NAMESPACE)
CODE_CONFIG_MAP = os.getenv("CODE_CONFIG_MAP", "api-conformance-code")
RUNNER_IMAGE = os.getenv("RUNNER_IMAGE", "schemathesis/schemathesis:4.29.1@sha256:e276982651536cb60c316f805a822b469bbf0d27544794fbeed42eeb957278e0")
APP_ID = os.getenv("GITHUB_APP_ID", "")
PRIVATE_KEY = Path(os.getenv("GITHUB_PRIVATE_KEY_PATH", "/github-app/private-key.pem"))
REPOSITORY_INSTALLATIONS = json.loads(os.getenv("GITHUB_REPOSITORY_INSTALLATIONS", "{}"))
RESULT_BINDINGS = json.loads(os.getenv("RESULT_REPOSITORY_BINDINGS", "{}"))
HOST_IDENTITY_EGRESS_IPS = set(json.loads(os.getenv("HOST_IDENTITY_EGRESS_IPS", "[]")))
APP_PERMISSIONS = {"actions": "write", "checks": "write", "contents": "read", "issues": "write", "metadata": "read"}
DISCOVERY_PATHS = ("/openapi.json", "/swagger.json", "/openapi.yaml")
MAX_JOB_DEADLINE_SECONDS = 930
ORPHAN_GRACE_SECONDS = 600
_last_discovery = 0.0


def now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: datetime | None = None) -> str:
    return (value or now()).isoformat().replace("+00:00", "Z")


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


def github_jwt():
    issued = int(time.time())
    header = b64url(b'{"alg":"RS256","typ":"JWT"}')
    payload = b64url(json.dumps({"iat": issued - 30, "exp": issued + 540, "iss": APP_ID}, separators=(",", ":")).encode())
    signing = f"{header}.{payload}".encode()
    digest = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(signing).digest()
    modulus, private_exponent = rsa_private_numbers(PRIVATE_KEY.read_bytes())
    size = (modulus.bit_length() + 7) // 8
    encoded = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    signature = pow(int.from_bytes(encoded, "big"), private_exponent, modulus).to_bytes(size, "big")
    return f"{header}.{payload}.{b64url(signature)}"


class NoGitHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ContractError("GitHub redirects are forbidden")


def http_json(url: str, token: str, method: str = "GET", body: dict | None = None):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "api.github.com" or parsed.fragment:
        raise ContractError("unexpected GitHub API origin")
    raw = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=raw, method=method, headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "Content-Type": "application/json", "User-Agent": "re8ch-api-conformance",
        "X-GitHub-Api-Version": "2026-03-10",
    })
    with urllib.request.build_opener(NoGitHubRedirect()).open(request, timeout=20) as response:
        return json.load(response) if response.length != 0 else {}


class PublicationError(Exception):
    def __init__(self, stage: str, error: Exception):
        self.stage = stage if stage in {"app_installation", "app_token", "commit_lookup",
                                        "check_projection", "dispatch", "issue_projection"} else "receipt"
        reason = getattr(error, "reason", error)
        if isinstance(error, urllib.error.HTTPError):
            self.category = "http_rejected"
        elif isinstance(reason, ssl.SSLCertVerificationError):
            self.category = "tls_verification"
        elif isinstance(reason, (TimeoutError, socket.timeout)):
            self.category = "timeout"
        elif isinstance(reason, socket.gaierror):
            self.category = "dns"
        elif isinstance(error, urllib.error.URLError):
            self.category = "transport"
        else:
            self.category = "contract"
        super().__init__("publication failed")


def publication_request(stage: str, *args):
    try:
        return http_json(*args)
    except Exception as error:
        raise PublicationError(stage, error) from None


def publication_failure(error: Exception) -> dict:
    # Never persist exception text, headers, request URLs or response bodies.
    if isinstance(error, PublicationError):
        return {"publication": "blocked", "publicationReason": "PublicationError",
                "publicationStage": error.stage, "publicationErrorClass": error.category}
    return {"publication": "blocked", "publicationReason": "ContractError",
            "publicationStage": "receipt", "publicationErrorClass": "contract"}


def installation_token(installation_id: str, repository: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ContractError("invalid repository")
    if not installation_id.isdecimal() or REPOSITORY_INSTALLATIONS.get(repository) != installation_id:
        raise ContractError("unreviewed repository installation")
    if not APP_ID or not installation_id or not PRIVATE_KEY.is_file():
        raise ContractError("GitHub App is not configured")
    jwt = github_jwt()
    installation = publication_request("app_installation", f"https://api.github.com/repos/{repository}/installation", jwt)
    if str(installation.get("id")) != installation_id or str(installation.get("app_id")) != APP_ID:
        raise ContractError("repository installation mismatch")
    result = publication_request("app_token", f"https://api.github.com/app/installations/{installation_id}/access_tokens", jwt, "POST",
                       {"repositories": [repository.split("/")[1]], "permissions": APP_PERMISSIONS})
    return result["token"]


def kube_request(method: str, path: str, body: dict | None = None, content_type: str = "application/json"):
    host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT_HTTPS"]
    token = Path("/var/run/secrets/kubernetes.io/serviceaccount/token").read_text().strip()
    raw = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"https://{host}:{port}{path}", data=raw, method=method,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": content_type})
    context = ssl.create_default_context(cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
    # Kubernetes traffic must stay on the cluster path even when GitHub API
    # traffic uses HTTPS_PROXY. urllib does not interpret NO_PROXY CIDRs.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    with opener.open(request, timeout=15) as response:
        return json.load(response) if response.length != 0 else {}


def list_resource(plural: str):
    return kube_request("GET", f"/apis/{GROUP}/{VERSION}/namespaces/{NAMESPACE}/{plural}").get("items", [])


def patch_status(plural: str, name: str, status: dict, *, resource_version: str | None = None):
    body = {"status": status}
    if resource_version is not None:
        body["metadata"] = {"resourceVersion": resource_version}
    return kube_request("PATCH", f"/apis/{GROUP}/{VERSION}/namespaces/{NAMESPACE}/{plural}/{name}/status",
                        body, "application/merge-patch+json")


def due(status: dict, key: str, seconds: int) -> bool:
    value = status.get(key)
    if not value:
        return True
    try:
        return (now() - datetime.fromisoformat(value.replace("Z", "+00:00"))).total_seconds() >= seconds
    except ValueError:
        return True


def active_runs():
    return [item for item in list_resource("apiconformanceruns")
            if item.get("status", {}).get("phase", "Pending") in {"Pending", "Starting", "Running"}]


def create_run(target: dict, mode: str, trigger: str, run_name: str | None = None) -> None:
    validate_target(target["spec"])
    network = target["spec"].get("network", {})
    if network.get("pinnedEgressEntity") == "host":
        if not set(network["pinnedEgressIPs"].values()).issubset(HOST_IDENTITY_EGRESS_IPS):
            raise ContractError("host identity egress IP is not approved by the cluster")
    if RUNNER_NAMESPACE != NAMESPACE and target["spec"].get("authSecretRef"):
        raise ContractError("isolated runners require the credential broker, not static auth Secrets")
    if mode not in {"read", "mutation"}:
        raise ContractError("invalid run mode")
    target_name = target["metadata"]["name"]
    if run_name is None:
        run_name = f"{target_name}-{mode}-{int(time.time())}"
        run = {
            "apiVersion": f"{GROUP}/{VERSION}", "kind": "APIConformanceRun",
            "metadata": {"name": run_name, "namespace": NAMESPACE, "labels": {"conformance.re8ch.com/target": target_name}},
            "spec": {"targetRef": target_name, "mode": mode, "trigger": trigger,
                     "commit": target["spec"].get("commit", ""), "imageDigest": target["spec"].get("imageDigest", ""),
                     "publication": authority(target)},
        }
        kube_request("POST", f"/apis/{GROUP}/{VERSION}/namespaces/{NAMESPACE}/apiconformanceruns", run)
    # Persist the lock before submitting a Job. Lost responses and restarts must
    # never schedule a second mutation for an already-created Run.
    patch_status("apiconformanceruns", run_name, {"phase": "Starting", "startedAt": timestamp()})
    target_json = json.dumps(target["spec"], separators=(",", ":"), sort_keys=True)
    env = [
        {"name": "TARGET_NAME", "value": target_name}, {"name": "RUN_ID", "value": run_name},
        {"name": "RUN_MODE", "value": mode}, {"name": "TARGET_JSON", "value": target_json},
    ]
    auth = target["spec"].get("authSecretRef")
    if auth:
        env.append({"name": "AUTHORIZATION", "valueFrom": {"secretKeyRef": {"name": auth["name"], "key": auth.get("key", "authorization")}}})
    allowed_hosts = target["spec"].get("network", {}).get("allowedHosts", [])
    pinned_ips = target["spec"].get("network", {}).get("pinnedEgressIPs", {})
    job = {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": run_name, "namespace": RUNNER_NAMESPACE,
                     "labels": {"app.kubernetes.io/name": "api-conformance-runner", "conformance.re8ch.com/run": run_name}},
        "spec": {"suspend": True, "backoffLimit": 0, "activeDeadlineSeconds": min(MAX_JOB_DEADLINE_SECONDS, int(target["spec"].get("limits", {}).get("timeoutSeconds", 600)) + 60),
                 "ttlSecondsAfterFinished": 604800,
                 "template": {"metadata": {"labels": {"app.kubernetes.io/name": "api-conformance-runner", "conformance.re8ch.com/run": run_name}},
                              "spec": {"automountServiceAccountToken": False, "restartPolicy": "Never",
                                       "securityContext": {"runAsNonRoot": True, "runAsUser": 65532, "runAsGroup": 65532, "seccompProfile": {"type": "RuntimeDefault"}},
                                       "containers": [{"name": "runner", "image": RUNNER_IMAGE, "command": ["python", "/app/runner.py"],
                                                       "env": env, "resources": {"requests": {"cpu": "50m", "memory": "128Mi"}, "limits": {"cpu": "500m", "memory": "512Mi"}},
                                                       "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                                                       "volumeMounts": [{"name": "code", "mountPath": "/app", "readOnly": True}, {"name": "tmp", "mountPath": "/tmp"}]}],
                                       "volumes": [{"name": "code", "configMap": {"name": CODE_CONFIG_MAP}}, {"name": "tmp", "emptyDir": {"sizeLimit": "64Mi"}}]}}},
    }
    if pull_secret := os.getenv("RUNNER_PULL_SECRET"):
        job["spec"]["template"]["spec"]["imagePullSecrets"] = [{"name": pull_secret}]
    if pinned_ips:
        # /etc/hosts resolves the reviewed address before DNS. A pinned run
        # cannot silently follow an unrelated public DNS answer.
        by_address: dict[str, list[str]] = {}
        for host, address in pinned_ips.items():
            by_address.setdefault(address, []).append(host)
        job["spec"]["template"]["spec"]["hostAliases"] = [
            {"ip": address, "hostnames": sorted(hosts)} for address, hosts in sorted(by_address.items())
        ]
    # Isolated runners execute the code baked into the signed image, not a
    # cross-namespace ConfigMap or a volume from the App key namespace.
    if RUNNER_NAMESPACE != NAMESPACE:
        job_spec = job["spec"]["template"]["spec"]
        job_spec["volumes"] = [v for v in job_spec["volumes"] if v["name"] != "code"]
        job_spec["containers"][0]["volumeMounts"] = [v for v in job_spec["containers"][0]["volumeMounts"] if v["name"] != "code"]
    created = kube_request("POST", f"/apis/batch/v1/namespaces/{RUNNER_NAMESPACE}/jobs", job)
    unpinned_hosts = [host for host in allowed_hosts if host not in pinned_ips]
    egress = []
    if unpinned_hosts:
        egress.extend([
            {"toEndpoints": [{"matchLabels": {"k8s:io.kubernetes.pod.namespace": "kube-system", "k8s:app.kubernetes.io/name": "advanced-fabric-doh"}}],
             "toPorts": [{"ports": [{"port": "53", "protocol": "UDP"}, {"port": "53", "protocol": "TCP"}],
                          "rules": {"dns": [{"matchPattern": "*"}]}}]},
            {"toFQDNs": [{"matchName": host} for host in unpinned_hosts],
             "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]},
        ])
    if pinned_ips:
        peer = ({"toEntities": ["host"]} if target["spec"]["network"].get("pinnedEgressEntity") == "host"
                else {"toCIDR": [f"{address}/32" for address in sorted(set(pinned_ips.values()))]})
        egress.append({**peer, "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]})
    policy = {
        "apiVersion": "cilium.io/v2", "kind": "CiliumNetworkPolicy",
        "metadata": {"name": run_name, "namespace": RUNNER_NAMESPACE,
                     "ownerReferences": [{"apiVersion": "batch/v1", "kind": "Job", "name": run_name,
                                           "uid": created["metadata"]["uid"], "controller": True, "blockOwnerDeletion": True}]},
        "spec": {"endpointSelector": {"matchLabels": {"conformance.re8ch.com/run": run_name}},
                 "egress": egress},
    }
    kube_request("POST", f"/apis/cilium.io/v2/namespaces/{RUNNER_NAMESPACE}/ciliumnetworkpolicies", policy)
    # The Job must not start before its per-run deny-by-default policy exists.
    # If either write fails, it stays suspended and the persisted Run lock
    # prevents a duplicate or an unconfined retry.
    kube_request("PATCH", f"/apis/batch/v1/namespaces/{RUNNER_NAMESPACE}/jobs/{run_name}",
                 {"spec": {"suspend": False}}, "application/merge-patch+json")
    patch_status("apiconformanceruns", run_name, {"phase": "Running", "startedAt": timestamp(), "jobRef": run_name})


class PodLog(str):
    def __new__(cls, text, evidence, termination=""):
        value = str.__new__(cls, text)
        value.evidence, value.termination = evidence, termination
        return value


def pod_log(run_name: str, job: dict) -> str:
    evidence = {"version": 1, "reportSource": "missing_pod"}
    uid = job.get("metadata", {}).get("uid")
    if not isinstance(uid, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", uid):
        return PodLog("", {**evidence, "reportSource": "invalid_job_identity"})
    evidence["jobUID"] = uid
    query = urllib.parse.urlencode({"labelSelector": f"conformance.re8ch.com/run={run_name}"})
    pods = kube_request("GET", f"/api/v1/namespaces/{RUNNER_NAMESPACE}/pods?{query}").get("items", [])
    if not pods:
        return PodLog("", evidence)
    owned = [pod for pod in pods if any(owner.get("kind") == "Job" and owner.get("uid") == uid and
             owner.get("name") == job["metadata"]["name"] and owner.get("controller") is True
             for owner in pod.get("metadata", {}).get("ownerReferences", []))]
    if len(owned) != 1 or len(pods) != 1:
        return PodLog("", {**evidence, "reportSource": "ambiguous_pod_ownership"})
    pod = owned[0]
    pod_uid = pod.get("metadata", {}).get("uid")
    if not isinstance(pod_uid, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", pod_uid):
        return PodLog("", {**evidence, "reportSource": "invalid_pod_identity"})
    evidence["podUID"] = pod_uid
    terminated = [status.get("state", {}).get("terminated") for status in pod.get("status", {}).get("containerStatuses", [])
                  if status.get("name") == "runner"]
    if len(terminated) != 1 or not isinstance(terminated[0], dict):
        return PodLog("", {**evidence, "reportSource": "missing_termination"})
    termination = terminated[0]
    code = termination.get("exitCode")
    if type(code) is not int or not -255 <= code <= 255:
        return PodLog("", {**evidence, "reportSource": "invalid_termination"})
    evidence["containerExitCode"] = code
    reason = termination.get("reason")
    evidence["containerReason"] = reason if reason in {"Completed", "Error", "OOMKilled", "ContainerCannotRun", "DeadlineExceeded"} else "Other"
    name = pod["metadata"]["name"]
    host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT_HTTPS"]
    token = Path("/var/run/secrets/kubernetes.io/serviceaccount/token").read_text().strip()
    request = urllib.request.Request(f"https://{host}:{port}/api/v1/namespaces/{RUNNER_NAMESPACE}/pods/{name}/log?container=runner&tailLines=2",
                                     headers={"Authorization": f"Bearer {token}"})
    context = ssl.create_default_context(cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=15) as response:
            text = response.read(65536).decode("utf-8", "replace")
    except Exception as exc:
        evidence.update(reportSource="log_unavailable", collectionErrorClass=failure_class(exc))
        text = ""
    return PodLog(text, evidence, termination.get("message", "")[:4096])


def collected_report(run, text):
    evidence = dict(getattr(text, "evidence", {"version": 1, "reportSource": "unverified_log"}))
    raw = None
    for candidate in [str(text), getattr(text, "termination", "")]:
        try:
            raw = json.loads(next(line for line in reversed(candidate.splitlines()) if line.startswith("{")))
            if not isinstance(raw, dict):
                continue
            report = project_report(raw, run)
            if report["status"] == "passed" and evidence.get("containerExitCode", 0) != 0:
                evidence["reportSource"] = "process_report_mismatch"
                raise ContractError("passing report disagrees with process exit")
            evidence["reportSource"] = "validated_summary"
            if report["status"] == "failed" and "failureEvidence" in raw:
                try:
                    evidence["runner"] = project_failure_receipt(raw["failureEvidence"], report["schemaSha256"])
                    if (not evidence["runner"]["reportAvailable"] and any(report["counts"].values())):
                        raise ContractError("missing engine report cannot establish counters")
                    evidence["reportSource"] = "runner_failure_receipt"
                except (ContractError, TypeError, KeyError):
                    evidence.pop("runner", None)
                    evidence["reportSource"] = "invalid_runner_evidence"
                    return failed_report(run), evidence
            return report, evidence
        except (ValueError, TypeError, StopIteration, KeyError):
            # f91's early failure has no identity or engine evidence. The exact
            # Job-owned Pod binds its error class only; never admit it as pass.
            if (isinstance(raw, dict) and set(raw) == {"version", "status", "reason"} and
                    raw.get("version") == 1 and raw.get("status") == "failed" and
                    raw.get("reason") in FAILURE_CLASSES):
                evidence.update(reportSource="legacy_early_failure", errorClass=raw["reason"], stage="unknown")
                return failed_report(run), evidence
    if evidence["reportSource"] in {"unverified_log", "missing_pod"} and str(text):
        evidence["reportSource"] = "invalid_report"
    return failed_report(run), evidence


def publish(target: dict, report: dict, streak: int) -> None:
    github = target["spec"].get("github", {})
    repository, sha, name = target["spec"]["repository"], target["spec"]["commit"], target["metadata"]["name"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ContractError("full commit SHA required")
    token = installation_token(str(github.get("installationId", "")), repository)
    commit = publication_request("commit_lookup", f"https://api.github.com/repos/{repository}/commits/{sha}", token)
    if commit.get("sha") != sha:
        raise ContractError("repository commit mismatch")
    conclusion = "neutral"
    receipt = hashlib.sha256(report["runId"].encode()).hexdigest()[:24]
    if os.getenv("RESULT_DELIVERY_MODE", "dispatch") != "oidc":
        publication_request("check_projection", f"https://api.github.com/repos/{repository}/check-runs", token, "POST", {
            "name": f"re8ch/schemathesis/{name[:32]}/history/{receipt}", "external_id": report["runId"],
            "head_sha": sha, "status": "completed", "conclusion": conclusion,
            "output": {"title": f"Schemathesis {conclusion}", "summary": json.dumps(report, indent=2)[:60000]},
        })
    if os.getenv("RESULT_DELIVERY_MODE", "dispatch") == "oidc":
        inputs = {"run_id": report["runId"]}
    else:
        encoded = base64.b64encode(json.dumps(report, separators=(",", ":"), sort_keys=True).encode()).decode()
        inputs = {"report": encoded, "run_id": report["runId"]}
    publication_request("dispatch", f"https://api.github.com/repos/{repository}/actions/workflows/re8ch-schemathesis-result.yml/dispatches", token, "POST",
              {"ref": target["spec"].get("branch", "main"), "inputs": inputs})
    if report.get("status") == "passed":
        # A historical v1 result lacks a complete execution-policy identity.
        # It must not recover the current target's shared regression issue.
        return
    marker = f"[Schemathesis] regression: {name}"
    issues = publication_request("issue_projection", f"https://api.github.com/repos/{repository}/issues?state=all&per_page=100", token)
    issue = next((item for item in issues if item.get("title") == marker and "pull_request" not in item), None)
    if report.get("status") == "failed":
        uncertain = (report.get("mode") == "mutation" or report.get("lifecycle", {}).get("cleanup") == "failed"
                     or report.get("lifecycle", {}).get("reversal") == "failed")
        priority = "**Priority: high — mutation testing is blocked until cleanup/reversal is reviewed.**\n\n" if uncertain else ""
        body = "Automated production-canary API conformance regression.\n\n" + priority + "```json\n" + json.dumps(report, indent=2) + "\n```\n"
        if issue:
            publication_request("issue_projection", f"https://api.github.com/repos/{repository}/issues/{issue['number']}", token, "PATCH", {"state": "open", "body": body})
        else:
            publication_request("issue_projection", f"https://api.github.com/repos/{repository}/issues", token, "POST", {"title": marker, "body": body})


def complete_job_lists() -> dict[str, dict[str, dict]]:
    """An incomplete or failed read is never evidence that an old Job vanished."""
    result = {}
    for namespace in dict.fromkeys((RUNNER_NAMESPACE, NAMESPACE)):
        jobs, continuation, seen = {}, "", set()
        while True:
            path = f"/apis/batch/v1/namespaces/{namespace}/jobs"
            if continuation:
                path += "?" + urllib.parse.urlencode({"continue": continuation})
            page = kube_request("GET", path)
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise ContractError("incomplete Job list")
            metadata = page.get("metadata", {})
            if not isinstance(metadata, dict):
                raise ContractError("invalid Job list metadata")
            for job in page["items"]:
                meta = job.get("metadata", {}) if isinstance(job, dict) else {}
                name = meta.get("name")
                if not isinstance(name, str) or not name or meta.get("namespace", namespace) != namespace:
                    raise ContractError("invalid namespaced Job list")
                jobs[name] = job
            continuation = metadata.get("continue", "")
            if not isinstance(continuation, str):
                raise ContractError("invalid Job list cursor")
            if not continuation:
                if metadata.get("remainingItemCount", 0):
                    raise ContractError("incomplete Job list pagination")
                break
            if continuation in seen or len(seen) >= 100:
                raise ContractError("incomplete Job list pagination")
            seen.add(continuation)
        result[namespace] = jobs
    return result


def orphan_deadline_elapsed(run: dict) -> bool:
    values = [run.get("metadata", {}).get("creationTimestamp")]
    status = run.get("status", {})
    if "startedAt" in status:
        values.append(status["startedAt"])
    dates = []
    for value in values:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return False
            dates.append(parsed)
        except (AttributeError, TypeError, ValueError):
            return False
    return (now() - max(dates)).total_seconds() > MAX_JOB_DEADLINE_SECONDS + ORPHAN_GRACE_SECONDS


def current_publication(run: dict, target: dict | None) -> bool:
    if not target:
        return False
    try:
        publication_target(run)
        return run["spec"]["publication"] == authority(target) and admitted_read_matches(run,target)
    except (ContractError, KeyError, TypeError):
        return False


def persist_mutation_block(run: dict, target: dict | None, reason: str) -> None:
    if run.get("status", {}).get("mutationBlockedReason") == "unknown_requires_review":
        reason = "unknown_requires_review"
    status = {"mutationBlockedReason": reason}
    status["mutationBlocked"] = True
    # Persist on the Run first, without releasing its slot. If a later target
    # patch fails, the next reconciliation restores the block before scheduling.
    if any(run.get("status", {}).get(key) != value for key, value in status.items()):
        patch_status("apiconformanceruns", run["metadata"]["name"], status)
        run.setdefault("status", {}).update(status)
    target_status = dict(status)
    if target and target.get("status", {}).get("mutationBlockedReason") == "unknown_requires_review":
        target_status["mutationBlockedReason"] = "unknown_requires_review"
    if target and any(target.get("status", {}).get(key) != value for key, value in target_status.items()):
        updated = patch_status("apiconformancetargets", target["metadata"]["name"], target_status)
        target.setdefault("status", {}).update(target_status)
        observed = dict(updated) if isinstance(updated, dict) else {}
        metadata = observed.get("metadata", {})
        if (isinstance(metadata, dict) and metadata.get("name") == target["metadata"]["name"] and
                isinstance(metadata.get("resourceVersion"), str) and metadata["resourceVersion"] and
                isinstance(observed.get("spec"), dict) and isinstance(observed.get("status"), dict) and
                all(observed["status"].get(key) == value for key, value in target_status.items())):
            # This non-CAS write may have observed a concurrent spec change.
            # Never pair its fresh resourceVersion with our stale authority.
            target.clear()
            target.update(observed)
        else:
            # A partial acknowledgement cannot authorize a later acceptance CAS.
            target["metadata"].pop("resourceVersion", None)


def finish_run(run: dict, report: dict, target: dict | None, *, orphan: bool = False, failure_evidence: dict | None = None) -> None:
    mode = run["spec"]["mode"]
    unknown_mutation = mode == "mutation" and run.get("status", {}).get("mutationBlockedReason") == "unknown_requires_review"
    if unknown_mutation:
        # A late Job/report cannot silently discharge a durable unknown-write
        # review block, even if its cleanup field claims success.
        report = failed_report(run)
    if mode == "mutation" and report.get("status") != "passed":
        persist_mutation_block(run, target, "unknown_requires_review" if orphan else "mutation_run_failed_requires_review")
    target_version = target.get("metadata", {}).get("resourceVersion") if target else None
    matches = current_publication(run, target) and isinstance(target_version, str) and bool(target_version)
    previous = int(target.get("status", {}).get("consecutivePasses", 0)) if matches and report.get("status") == "passed" else 0
    streak = previous + 1 if matches and report.get("status") == "passed" else 0
    if target and target.get("status", {}).get("mutationBlocked"):
        # A passing read cannot close the rolling unknown-mutation regression.
        streak = 0
    completion = {"phase": "Succeeded" if report.get("status") == "passed" else "Failed",
                  "finishedAt": timestamp(), "result": report}
    if report.get("status") != "passed" and failure_evidence is not None:
        completion["failureEvidence"] = failure_evidence
    if unknown_mutation:
        completion.update(reason="mutation_unknown_requires_review", executionState="unknown")
    if orphan:
        completion.update(reason="orphan_job_missing", executionState="unknown")
    if os.getenv("RESULT_DELIVERY_MODE", "dispatch") == "oidc":
        try:
            repository = publication_target(run)["spec"]["repository"]
            completion["delivery"] = delivery_record(run, report, RESULT_BINDINGS.get(repository), timestamp(now() + timedelta(hours=1)))
        except Exception:
            completion["publication"] = "blocked"
    patch_status("apiconformanceruns", run["metadata"]["name"], completion)
    publication = {"publicationAttempts": 1, "publicationLastAttemptAt": timestamp()}
    patch_status("apiconformanceruns", run["metadata"]["name"],
                 {**publication, "publication": "in_flight"})
    try:
        if completion.get("publication") == "blocked":
            raise ContractError("delivery initialization blocked")
        # Historical results always retain their own immutable v1 authority.
        publish(publication_target(run), report, streak)
        publication["publication"] = "published"
    except Exception as exc:
        publication.update(publication_failure(exc))
    patch_status("apiconformanceruns", run["metadata"]["name"], publication)
    if matches:
        status = {"consecutivePasses": streak, "lastResult": report.get("status"),
                  "lastRunRef": run["metadata"]["name"], **publication}
        # An orphan is an unknown execution, not a newly executed conformance
        # check. Do not postpone a reviewed replacement read by its schedule.
        if not orphan:
            status["lastReadAt" if mode == "read" else "lastMutationAt"] = timestamp()
        # A target may change while its historical result is being published.
        # Kubernetes must reject this update if that observation is stale.
        updated = patch_status("apiconformancetargets", target["metadata"]["name"], status, resource_version=target_version)
        target.setdefault("status", {}).update(status)
        if isinstance(updated, dict) and updated.get("metadata", {}).get("resourceVersion"):
            target["metadata"]["resourceVersion"] = updated["metadata"]["resourceVersion"]



def retry_publication(run: dict) -> None:
    status = run.get("status", {})
    if (os.getenv("RESULT_DELIVERY_MODE", "dispatch") != "oidc" or
            status.get("phase") not in {"Succeeded", "Failed"} or
            status.get("publication") != "blocked" or
            status.get("publicationStage") not in {"app_installation", "app_token", "commit_lookup"} or
            status.get("publicationErrorClass") not in {"timeout", "dns", "transport"}):
        return
    attempts = status.get("publicationAttempts")
    if type(attempts) is not int or not 1 <= attempts < 3:
        return
    try:
        last = datetime.fromisoformat(status["publicationLastAttemptAt"].replace("Z", "+00:00"))
        delivery = status["delivery"]
        expires = datetime.fromisoformat(delivery["expiresAt"].replace("Z", "+00:00"))
        if now() - last < timedelta(seconds=60) or now() >= expires or delivery.get("claimed") is not False:
            return
        report = project_report(status["result"], run)
        repository = publication_target(run)["spec"]["repository"]
        expected = delivery_record(run, report, RESULT_BINDINGS.get(repository), delivery["expiresAt"])
        if delivery != expected:
            return
    except (KeyError, TypeError, ValueError, ContractError):
        return
    # CAS is mandatory. A concurrent delivery claim, retry or Run edit aborts.
    version = run.get("metadata", {}).get("resourceVersion")
    if not version:
        return
    attempt = {"publicationAttempts": attempts + 1, "publicationLastAttemptAt": timestamp(),
               "publication": "in_flight"}
    patch_status("apiconformanceruns", run["metadata"]["name"], attempt, resource_version=version)
    try:
        publish(publication_target(run), report, 0)
        outcome = {"publication": "published"}
    except Exception as error:
        outcome = publication_failure(error)
    patch_status("apiconformanceruns", run["metadata"]["name"], {**attempt, **outcome})


def collect_runs(targets: dict[str, dict]) -> None:
    jobs = complete_job_lists()
    runs = list_resource("apiconformanceruns")
    for run in runs:
        if run.get("spec", {}).get("mode") == "mutation" and run.get("status", {}).get("mutationBlocked"):
            persist_mutation_block(run, targets.get(run["spec"]["targetRef"]),
                                   run["status"].get("mutationBlockedReason", "unknown_requires_review"))
    for run in runs:
        phase = run.get("status", {}).get("phase", "Pending")
        if phase in {"Succeeded", "Failed"}:
            retry_publication(run)
        if phase not in {"Starting", "Running", "Pending"} or (phase == "Pending" and run["spec"].get("trigger") == "manual"):
            continue
        name = run["metadata"]["name"]
        job_ref = run.get("status", {}).get("jobRef", name)
        if not isinstance(job_ref, str) or not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", job_ref):
            continue
        job = jobs[RUNNER_NAMESPACE].get(job_ref)
        if not job:
            # Older Jobs may have lived in the controller namespace. A known
            # Job there, including an active one, is not an orphan observation.
            if any(job_ref in items or name in items for items in jobs.values()) or not orphan_deadline_elapsed(run):
                continue
            if run["spec"].get("mode") == "probe":
                patch_status("apiconformanceruns", name, {"phase": "Failed", "finishedAt": timestamp(),
                             "reason": "orphan_job_missing", "executionState": "unknown"})
            else:
                finish_run(run, failed_report(run), targets.get(run["spec"]["targetRef"]), orphan=True)
            continue
        if not (job.get("status", {}).get("succeeded") or job.get("status", {}).get("failed")):
            continue
        if run["spec"].get("mode") == "probe":
            from release_projection_controller import collect
            collect(run, job, kube_request, patch_status)
            continue
        try:
            text = pod_log(name, job)
            report, evidence = collected_report(run, text)
            if report.get("status") == "passed" and (job.get("status", {}).get("failed") or
                                                       not job.get("status", {}).get("succeeded")):
                report = failed_report(run)
                evidence["reportSource"] = "job_report_mismatch"
        except Exception as exc:
            report = failed_report(run)
            evidence = {"version": 1, "reportSource": "collection_error", "collectionErrorClass": failure_class(exc)}
        finish_run(run, report, targets.get(run["spec"]["targetRef"]), failure_evidence=evidence)


def discovery_sources() -> list[dict]:
    sources = []
    paths = (
        "/apis/gateway.networking.k8s.io/v1/httproutes",
        "/apis/networking.k8s.io/v1/ingresses",
        "/api/v1/services",
    )
    for path in paths:
        try:
            sources.extend(kube_request("GET", path).get("items", []))
        except urllib.error.HTTPError as exc:
            if exc.code not in (403, 404):
                raise
    return sources


def source_candidate(item: dict) -> tuple[str, str, str] | None:
    metadata = item.get("metadata", {})
    annotations = metadata.get("annotations", {}) or {}
    repository = annotations.get("conformance.re8ch.com/repository", "")
    installation_id = annotations.get("conformance.re8ch.com/github-installation-id", "")
    if not repository or not installation_id:
        return None
    if base := annotations.get("conformance.re8ch.com/base-url"):
        return base.rstrip("/"), repository, installation_id
    kind = item.get("kind")
    if kind == "HTTPRoute":
        hosts = item.get("spec", {}).get("hostnames", [])
    elif kind == "Ingress":
        hosts = [rule.get("host") for rule in item.get("spec", {}).get("rules", [])]
    else:
        hosts = []
    host = next((value for value in hosts if value and "*" not in value), None)
    return (f"https://{host}", repository, installation_id) if host else None


def discover_schema(base_url: str) -> tuple[str, str] | None:
    for path in DISCOVERY_PATHS:
        try:
            request = urllib.request.Request(base_url + path, headers={"Accept": "application/json, application/yaml"})
            with urllib.request.urlopen(request, timeout=8) as response:
                if response.status != 200:
                    continue
                raw = response.read(4 * 1024 * 1024 + 1)
                if len(raw) > 4 * 1024 * 1024:
                    continue
                return base_url + path, hashlib.sha256(raw).hexdigest()
        except Exception:
            continue
    return None


def onboarding_issue(repository: str, installation_id: str, base_url: str, schema_url: str, digest: str) -> None:
    token = installation_token(installation_id, repository)
    host = urllib.parse.urlparse(base_url).hostname
    title = f"[Schemathesis] onboarding: {host}"
    issues = http_json(f"https://api.github.com/repos/{repository}/issues?state=all&per_page=100", token)
    if any(item.get("title") == title for item in issues if "pull_request" not in item):
        return
    suggested = {
        "version": 1, "baseUrl": base_url, "schema": {"url": schema_url, "sha256": digest},
        "network": {"allowedHosts": sorted({host})}, "operations": {"readOperationIds": [], "mutationOperationIds": []},
        "limits": {"maxExamples": 25, "maxRequests": 500, "ratePerSecond": 1, "timeoutSeconds": 600},
    }
    body = ("A managed route exposes an OpenAPI document but has no reviewed APIConformanceTarget. "
            "Discovery did not execute any API operation. Review operation ownership, authentication, and cleanup before enabling it.\n\n"
            "Suggested `.re8ch/api-conformance.yaml`:\n```json\n" + json.dumps(suggested, indent=2) + "\n```\n")
    http_json(f"https://api.github.com/repos/{repository}/issues", token, "POST", {"title": title, "body": body})


def discover(targets: dict[str, dict]) -> None:
    global _last_discovery
    if os.getenv("DISCOVERY_ENABLED", "false") != "true":
        return
    if time.monotonic() - _last_discovery < 86400:
        return
    _last_discovery = time.monotonic()
    configured = {urllib.parse.urlparse(item["spec"]["baseUrl"]).hostname for item in targets.values()}
    seen = set()
    for item in discovery_sources():
        candidate = source_candidate(item)
        if not candidate:
            continue
        base_url, repository, installation_id = candidate
        host = urllib.parse.urlparse(base_url).hostname
        if not host or host in configured or (repository, host) in seen:
            continue
        seen.add((repository, host))
        if found := discover_schema(base_url):
            try:
                onboarding_issue(repository, installation_id, base_url, found[0], found[1])
            except Exception as exc:
                print(json.dumps({"level": "warning", "event": "discovery-publication-blocked", "error": type(exc).__name__}), flush=True)


def admitted_read_matches(run: dict, target: dict) -> bool:
    """Only the opt-in PG profile is UID/generation/policy-bound here.

    v1 manual Runs retain their existing protocol. A request under this profile
    never executes after target recreation or a reviewed spec change.
    """
    spec = run.get("spec", {})
    binding = spec.get("operationBinding")
    annotations = run.get("metadata", {}).get("annotations", {})
    if binding is None and "conformance.re8ch.com/request-profile" not in annotations:
        return True
    if (not isinstance(binding, dict) or set(binding) != {"profile", "operationId", "requestHash", "targetUID", "targetGeneration", "targetSpecSha256"}
            or binding.get("profile") != "identity-public-denial-read/v1" or not target):
        return False
    operation = binding.get("operationId", "")
    if not isinstance(operation, str) or not re.fullmatch(r"op_[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", operation):
        return False
    target_metadata = target["metadata"]
    target_hash = "sha256:" + hashlib.sha256(json.dumps(target["spec"], sort_keys=True,
        separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    return (run["metadata"].get("name") == "identity-read-" + operation[3:].replace("-", "") and
            run["metadata"].get("namespace") == NAMESPACE and
            set(spec) == {"targetRef", "mode", "trigger", "commit", "imageDigest", "publication", "operationBinding"} and
            spec.get("targetRef") == target_metadata.get("name") == "identity-public-denial-contract" and
            spec.get("mode") == "read" and spec.get("trigger") == "manual" and
            binding["targetUID"] == target_metadata.get("uid") and
            type(binding["targetGeneration"]) is int and binding["targetGeneration"] == target_metadata.get("generation") and
            binding["targetSpecSha256"] == target_hash and isinstance(binding["requestHash"], str) and
            bool(re.fullmatch(r"sha256:[0-9a-f]{64}", binding["requestHash"])))


def reconcile() -> None:
    targets = {item["metadata"]["name"]: item for item in list_resource("apiconformancetargets")}
    collect_runs(targets)
    discover(targets)
    active = active_runs()
    running = [item for item in active if item.get("status", {}).get("phase") in {"Starting", "Running"}
               or (item.get("status", {}).get("phase", "Pending") == "Pending" and item["spec"].get("trigger") != "manual")]
    running_targets = {item["spec"]["targetRef"] for item in running}
    for run in active:
        phase = run.get("status", {}).get("phase", "Pending")
        if phase != "Pending" or run.get("spec", {}).get("trigger") != "manual":
            continue
        if run.get('spec', {}).get('mode') == 'probe':
            if len(running) < 2:
                from release_projection_controller import submit
                try:
                    submit(run, kube_request, patch_status)
                except ValueError:
                    patch_status('apiconformanceruns', run['metadata']['name'],
                                 {'phase': 'Failed', 'finishedAt': timestamp(), 'reason': 'invalid_projection_probe'})
                return
            continue
        target = targets.get(run.get("spec", {}).get("targetRef"))
        mode = run.get("spec", {}).get("mode")
        valid = (target and admitted_read_matches(run, target) and not target["spec"].get("suspend", False) and
                 run["spec"].get("commit") == target["spec"].get("commit") and
                 run["spec"].get("imageDigest") == target["spec"].get("imageDigest") and
                 run["spec"].get("publication") == authority(target) and
                 (mode == "read" or (mode == "mutation" and not target.get("status", {}).get("mutationBlocked") and
                                      bool(target["spec"].get("operations", {}).get("mutationOperationIds")))))
        if not valid:
            patch_status("apiconformanceruns", run["metadata"]["name"],
                         {"phase": "Failed", "finishedAt": timestamp(), "reason": "invalid_manual_request"})
            continue
        if len(running) < 2 and target["metadata"]["name"] not in running_targets:
            create_run(target, mode, "manual", run["metadata"]["name"])
            return
    if len(running) >= 2:
        return
    active_targets = running_targets
    for name, target in targets.items():
        if name in active_targets or target["spec"].get("suspend", False):
            continue
        try:
            validate_target(target["spec"])
        except ContractError as exc:
            patch_status("apiconformancetargets", name, {"ready": False, "reason": str(exc)})
            continue
        status = target.get("status", {})
        if due(status, "lastReadAt", int(target["spec"].get("schedule", {}).get("readSeconds", 21600))):
            create_run(target, "read", "schedule")
            return
        if (not status.get("mutationBlocked") and target["spec"].get("operations", {}).get("mutationOperationIds") and
                due(status, "lastMutationAt", int(target["spec"].get("schedule", {}).get("mutationSeconds", 86400)))):
            create_run(target, "mutation", "schedule")
            return


if __name__ == "__main__":
    while True:
        started = time.monotonic()
        try:
            reconcile()
        except Exception as exc:
            print(json.dumps({"level": "error", "event": "reconcile-failed", "error": type(exc).__name__}), flush=True)
        time.sleep(max(5, 60 - (time.monotonic() - started)))
