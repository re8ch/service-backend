"""Typed Cloud Platform operations used by the MCP transport adapter.

The module never loads credential bytes into a result. It passes credential
references to server-side executors and returns an operation/audit envelope.
"""

from __future__ import annotations

import base64
import hashlib
import contextlib
import json
import os
import re
import secrets
import shlex
import subprocess
import time
import tempfile
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "releases"))
from network_ownership import guard_kubectl, assert_platform_writable, check_live_ownership, named_api_path, NetworkProductOwned
import re8ch_observability as observation

SECRET_KEYS = {"data", "stringData", "token", "password", "privateKey", "clientSecret"}
READ_ONLY_KUBE_VERBS = {"get", "list", "watch", "logs", "events", "auth-can-i"}
AUTH_CONFIG_PATH = "clusters/re8ch/components/ops/dex-dual-issuer-authentication.yaml"
AUTH_RECONCILER_PATH = "clusters/re8ch/components/ops/authentication-config-reconciler.yaml"
PLATFORM_ROOT_PROFILES = {
    "release-transaction-journal-access": {
        "path": "operations/releases/platform-root-seed/release-transaction-journal-bootstrap.yaml",
        "objects": {("Role", "ai-operations", "main-tenant-runtime-ai-operations")},
    },
}
COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")
OPEN_OAUTH_REF = re.compile(r"^credential://open-oauth/re8ch/([0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$")
LEDGER_POSTGREST_CREDENTIAL_REF = re.compile(
    r"^credential://postgres/ledger/ledger_pgrst/([0-9a-f]{20})$"
)
AGENT_FEDERATION_WEBHOOK_CREDENTIAL_REF = "credential://tenant-secret/re8ch/re8ch-default/agent-federation-webhook-source"
AGENT_FEDERATION_COLLABORATION_WEBHOOK_CREDENTIAL_REF = "credential://tenant-secret/re8ch/re8ch-default/agent-federation-collaboration-webhook-source"
HARBOR_CREDENTIAL_REF = re.compile(r"^credential://harbor/([a-z0-9](?:[-a-z0-9]*[a-z0-9])?)/([0-9a-f]{32})$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
HARBOR_OIDC_ISSUER = "https://db-rw.re8ch.com/auth/v1"
PG_RE8CH_EXECUTOR_ROLE_DIGEST = "572049b67dfab8b1edb8edbb987d1b6d83bfb89886ea2feb79650760e3addce1"
SUPABASE_IDENTITY_EXECUTOR_ROLE_DIGEST = "ca84858e07129e3a011d027bf150a9f081399ab89b8fd19275691a61e235652c"
REVIEWED_ROLE_TAKEOVERS = {
    PG_RE8CH_EXECUTOR_ROLE_DIGEST: (
        "supabase-pg-re8ch", "identity-access-domain-supabase-pg-re8ch",
        "root-seed/identity-access-pg-re8ch-executor-access"),
    SUPABASE_IDENTITY_EXECUTOR_ROLE_DIGEST: (
        "supabase-identity", "identity-access-domain-supabase-identity",
        "root-seed/identity-access-supabase-identity-executor-access"),
}


def reviewed_role_takeover_policy(manifest: dict[str, Any], cluster_ref: str) -> dict[str, str] | None:
    if cluster_ref != "re8ch":
        return None
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    reviewed = REVIEWED_ROLE_TAKEOVERS.get(digest)
    metadata = manifest.get("metadata") or {}
    if (reviewed is None or manifest.get("apiVersion") != "rbac.authorization.k8s.io/v1" or
            manifest.get("kind") != "Role" or
            metadata.get("namespace") != reviewed[0] or metadata.get("name") != reviewed[1]):
        return None
    return {"policy": reviewed[2], "manifestDigest": "sha256:" + digest}


def kubernetes_resource_is(resource: str, expected: str) -> bool:
    """Match one exact Kubernetes resource, with optional plural and API group."""
    parts = resource.strip().lower().split(".", 1)
    if parts[0] not in {expected, expected + "s"}:
        return False
    if len(parts) == 1:
        return True
    return expected == "role" and parts[1] == "rbac.authorization.k8s.io"


class OperationError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: "[REDACTED]" if key in SECRET_KEYS else redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


@dataclass(frozen=True)
class Identity:
    subject: str
    groups: tuple[str, ...]


class OperationRunner:
    def __init__(self, executor: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run):
        self.executor = executor

    def run(self, argv: list[str], *, target: str, timeout: int = 30, stdin: str | None = None) -> dict[str, Any]:
        operation_id = f"op_{uuid.uuid4().hex}"
        started = time.time()
        try:
            with observation.phase("cloud.operation", backend_operation_id=operation_id):
                result = self.executor(argv, input=stdin, text=True, capture_output=True, timeout=timeout, check=False)
                if result.returncode:
                    observation.failure(error_category="command_exit")
        except subprocess.TimeoutExpired as exc:
            raise OperationError("BACKEND_TIMEOUT", f"{target} timed out", retryable=True) from exc
        return {
            "operationId": operation_id,
            "target": target,
            "exitCode": result.returncode,
            "stdout": result.stdout[-4_194_304:],
            "stderr": result.stderr[-262_144:],
            "truncated": len(result.stdout) > 4_194_304 or len(result.stderr) > 262_144,
            "durationMs": round((time.time() - started) * 1000),
            "auditRef": f"audit://operations/{operation_id}",
        }


class Inventory:
    def __init__(self, paths: list[Path]):
        items: list[dict[str, Any]] = []
        for path in paths:
            document = yaml.safe_load(path.read_text())
            items.extend(document.get("items", []))
        self.targets = {item["metadata"]["name"]: item for item in items}

    def list(self) -> list[dict[str, Any]]:
        return [redact(self.targets[name]) for name in sorted(self.targets)]

    def get(self, name: str) -> dict[str, Any]:
        if name not in self.targets:
            raise OperationError("TARGET_NOT_FOUND", name)
        return redact(self.targets[name])


class CloudPlatform:
    def __init__(self, inventory: Inventory, runner: OperationRunner, *, kubeconfig: str, ssh_config: str, cluster_ref: str = "re8ch"):
        self.inventory = inventory
        self.runner = runner
        self.kubeconfig = kubeconfig
        self.ssh_config = ssh_config
        self.cluster_ref = cluster_ref

    def cluster_bindings(self):
        from cluster_bindings import ClusterBindings, ProjectedMetadataReader
        return ClusterBindings.load(os.getenv("CLUSTER_BINDINGS_FILE", "/etc/re8ch-cluster-bindings/cluster-bindings.json"), ProjectedMetadataReader())

    @contextlib.contextmanager
    def for_cluster(self, cluster_ref, expected_digest=None):
        from cluster_bindings import BoundKubeconfig
        with observation.phase("cloud.binding"):
            binding = self.cluster_bindings().resolve(cluster_ref)
        if expected_digest and expected_digest != binding["bindingDigest"]:
            raise OperationError("CLUSTER_BINDING_CHANGED", "review the current cluster binding before execution")
        if binding["adapter"] == "local":
            ref = binding["apiServiceRef"]
            actual = self._kubectl(["get", "service", ref["name"], "--namespace", ref["namespace"], "-o", "json"])
            if actual["exitCode"] or self._json_stdout(actual).get("metadata", {}).get("uid") != ref["uid"]:
                raise OperationError("CLUSTER_BINDING_UNAVAILABLE", "native execution API differs from the reviewed self identity")
            yield self, binding
            return
        # kubectl intentionally omits bearer AuthInfo for an HTTP server. The
        # request-local relay adds this Pod's projected identity to the fixed
        # reviewed broker, whose existing TokenReview/grant checks still apply.
        from cluster_execution_proxy import interactive_transport
        trace_context = observation.current_carrier()
        trace_options = {"trace_context": trace_context} if trace_context is not None else {}
        with interactive_transport(binding, **trace_options) as config:
            yield CloudPlatform(self.inventory, self.runner, kubeconfig=BoundKubeconfig(config),
                                ssh_config=self.ssh_config, cluster_ref=cluster_ref), binding

    def nodes_list(self) -> dict[str, Any]:
        desired = [target for target in self.inventory.list() if "k3s-" in " ".join(target["spec"]["capabilities"])] if self.cluster_ref == "re8ch" else []
        live = self._kubectl(["get", "nodes", "-o", "json"])
        return {"desired": desired, "live": self._json_stdout(live), "operation": live}

    def nodes_get(self, name: str) -> dict[str, Any]:
        desired = self.inventory.get(name) if self.cluster_ref == "re8ch" else None
        live = self._kubectl(["get", "node", name, "-o", "json"])
        return {"desired": desired, "live": self._json_stdout(live), "operation": live}

    def node_reachability(self, name: str) -> dict[str, Any]:
        self.inventory.get(name)
        return self.runner.run(self._ssh_argv(name, ["hostname"]), target=name, timeout=15)

    def node_ssh_exec(self, name: str, argv: list[str], timeout: int = 30) -> dict[str, Any]:
        self.inventory.get(name)
        if not argv:
            raise OperationError("INVALID_ARGUMENT", "argv must not be empty")
        return self.runner.run(self._ssh_argv(name, argv), target=name, timeout=timeout)

    def kubectl_exec(self, argv: list[str], *, stdin: str | None = None, timeout: int = 30) -> dict[str, Any]:
        if not argv:
            raise OperationError("INVALID_ARGUMENT", "argv must not be empty")
        try:
            guard_kubectl(argv, stdin, self._network_owner_read)
        except NetworkProductOwned as error:
            raise OperationError("NETWORK_PRODUCT_OWNS_RESOURCE", str(error)) from None
        effective_argv = list(argv)
        reviewed_takeover = self._reviewed_legacy_takeover_preview(effective_argv, stdin)
        if reviewed_takeover:
            effective_argv.append("--force-conflicts")
        from plugin_http_transport import kubectl_prefix
        result = self.runner.run([*kubectl_prefix(self.kubeconfig), *effective_argv], target="re8ch-k3s" if self.cluster_ref == "re8ch" else self.cluster_ref, timeout=timeout, stdin=stdin)
        if reviewed_takeover:
            result["fieldOwnershipTakeover"] = reviewed_takeover
        return result

    def _network_owner_read(self, args, body):
        result = self.kubectl_exec(args, stdin=body)
        if result.get("exitCode") != 0:
            raise NetworkProductOwned("ownership preflight unavailable; refusing backend write")
        return result.get("stdout", "")

    def _reviewed_legacy_takeover_preview(self, argv: list[str], stdin: str | None) -> dict[str, str] | None:
        """Bridge the deployed wrapper's exact dry-run to the typed takeover policy."""
        if self.cluster_ref != "re8ch" or argv != [
            "apply", "--server-side", "--dry-run=server",
            "--field-manager=re8ch-cloud-platform", "-f", "-", "-o", "name",
        ] or stdin is None:
            return None
        try:
            manifest = json.loads(stdin)
        except json.JSONDecodeError:
            return None
        if not isinstance(manifest, dict):
            return None
        return reviewed_role_takeover_policy(manifest, self.cluster_ref)

    def _github_read(self, url: str, *, json_body: bool = False, limit: int = 1_048_576) -> Any:
        from github_authority import GitAuthorityReader, GitAuthorityError
        try:
            if not hasattr(self, "_git_authority_reader"):
                paths = {AUTH_CONFIG_PATH, AUTH_RECONCILER_PATH, *(p["path"] for p in PLATFORM_ROOT_PROFILES.values())}
                self._git_authority_reader = GitAuthorityReader(self.kubeconfig, paths)
            return self._git_authority_reader.read(url, json_body=json_body, limit=limit)
        except GitAuthorityError:
            raise OperationError("GIT_AUTHORITY_UNAVAILABLE", "authenticated reviewed Git authority unavailable", retryable=True) from None

    def reconcile_control_plane_authentication_config(self, commit_sha: str, *, apply: bool = False, plan_hash: str = "") -> dict[str, Any]:
        """Apply only the reviewed authentication ConfigMap and reconciler DaemonSet.

        The GitHub main head is the authority. Offline nodes are deliberately not a
        failure: the DaemonSet converges their host file when they return.
        """
        if not COMMIT_SHA.fullmatch(commit_sha or ""):
            raise OperationError("INVALID_ARGUMENT", "commitSha must be a full lowercase Git commit SHA")
        api = os.getenv("SERVICE_BACKEND_GITHUB_API", "https://api.github.com/repos/re8ch/service-backend").rstrip("/")
        raw = os.getenv("SERVICE_BACKEND_RAW_BASE", "https://raw.githubusercontent.com/re8ch/service-backend").rstrip("/")
        head = self._github_read(f"{api}/commits/main", json_body=True, limit=262_144)
        verification = ((head.get("commit") or {}).get("verification") or {}) if isinstance(head, dict) else {}
        if not isinstance(head, dict) or head.get("sha") != commit_sha or verification.get("verified") is not True:
            raise OperationError("UNREVIEWED_REVISION", "commitSha must equal the verified service-backend main head")
        auth_config = self._github_read(f"{raw}/{commit_sha}/{AUTH_CONFIG_PATH}")
        reconciler_text = self._github_read(f"{raw}/{commit_sha}/{AUTH_RECONCILER_PATH}")
        try:
            reconciler = yaml.safe_load(reconciler_text)
        except yaml.YAMLError as exc:
            raise OperationError("GIT_AUTHORITY_INVALID", "authentication reconciler YAML is invalid") from exc
        metadata = reconciler.get("metadata", {}) if isinstance(reconciler, dict) else {}
        labels = metadata.get("labels", {}) if isinstance(metadata, dict) else {}
        if (
            not isinstance(reconciler, dict)
            or reconciler.get("apiVersion") != "apps/v1"
            or reconciler.get("kind") != "DaemonSet"
            or metadata.get("name") != "re8ch-authentication-config-reconciler"
            or metadata.get("namespace") != "kube-system"
            or labels.get("app.kubernetes.io/name") != "re8ch-authentication-config-reconciler"
            or labels.get("app.kubernetes.io/component") != "control-plane"
        ):
            raise OperationError("GIT_AUTHORITY_INVALID", "authentication reconciler identity differs from the reviewed contract")
        digests = {
            "authenticationConfig": hashlib.sha256(auth_config.encode()).hexdigest(),
            "reconciler": hashlib.sha256(reconciler_text.encode()).hexdigest(),
        }
        expected_plan = hashlib.sha256(json.dumps({"commitSha": commit_sha, "digests": digests}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if apply and plan_hash != expected_plan:
            raise OperationError("PLAN_HASH_MISMATCH", "apply requires the exact current planHash")
        configmap = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": "re8ch-kube-apiserver-authentication-config",
                "namespace": "kube-system",
                "annotations": {"gitops.re8ch.com/revision": commit_sha},
            },
            "data": {"dex-dual-issuer-authentication.yaml": auth_config},
        }
        manifest = yaml.safe_dump_all([configmap, reconciler], sort_keys=False)
        argv = ["apply", "--server-side", "--field-manager=re8ch-auth-config-self-service", "-f", "-", "-o", "name"]
        if not apply:
            argv.insert(1, "--dry-run=server")
        operation = self._kubectl(argv, stdin=manifest)
        if operation["exitCode"] and "conflict" in str(operation.get("stderr", "")).lower():
            operation = self._guarded_authentication_config_cas(configmap, reconciler, apply)
        if operation["exitCode"]:
            raise OperationError("AUTH_CONFIG_RECONCILE_FAILED", "server-side authentication reconciliation failed", retryable=True)
        result: dict[str, Any] = {
            "commitSha": commit_sha,
            "planHash": expected_plan,
            "digests": digests,
            "applied": apply,
            "restartRequested": False,
            "offlineNodesTolerated": True,
            "operationId": operation["operationId"],
            "auditRef": operation["auditRef"],
        }
        if apply:
            status_operation = self._kubectl(["get", "daemonset", "re8ch-authentication-config-reconciler", "-n", "kube-system", "-o", "json"])
            live_operation = self._kubectl(["get", "--raw=/livez"])
            daemonset = self._json_stdout(status_operation) if status_operation["exitCode"] == 0 else None
            status = (daemonset or {}).get("status", {}) if isinstance(daemonset, dict) else {}
            result["daemonSet"] = {key: status.get(key, 0) for key in ("desiredNumberScheduled", "currentNumberScheduled", "numberReady", "numberAvailable", "numberUnavailable")}
            result["apiLive"] = live_operation["exitCode"] == 0 and live_operation["stdout"].strip() == "ok"
        return result

    def apply_platform_root_access(self, profile: str, digest: str, *, apply: bool = False,
                                   plan_hash: str = "") -> dict[str, Any]:
        """Apply one immutable, reviewed access profile with exact ownership takeover."""
        policy = PLATFORM_ROOT_PROFILES.get(profile)
        if policy is None or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or ""):
            raise OperationError("INVALID_ARGUMENT", "a fixed platform-root profile and immutable digest are required")
        api = os.getenv("SERVICE_BACKEND_GITHUB_API", "https://api.github.com/repos/re8ch/service-backend").rstrip("/")
        raw = os.getenv("SERVICE_BACKEND_RAW_BASE", "https://raw.githubusercontent.com/re8ch/service-backend").rstrip("/")
        head = self._github_read(f"{api}/commits/main", json_body=True, limit=262_144)
        verification = ((head.get("commit") or {}).get("verification") or {}) if isinstance(head, dict) else {}
        revision = head.get("sha") if isinstance(head, dict) else None
        if not COMMIT_SHA.fullmatch(revision or "") or verification.get("verified") is not True:
            raise OperationError("UNREVIEWED_REVISION", "service-backend main must have a verified head")
        source = self._github_read(f"{raw}/{revision}/{policy['path']}")
        try:
            documents = [item for item in yaml.safe_load_all(source) if item]
        except yaml.YAMLError as exc:
            raise OperationError("GIT_AUTHORITY_INVALID", "platform-root profile YAML is invalid") from exc
        allowed = policy["objects"]
        objects = [item for item in documents if (
            item.get("kind"), (item.get("metadata") or {}).get("namespace"),
            (item.get("metadata") or {}).get("name"),
        ) in allowed]
        identities = {(item["kind"], item["metadata"]["namespace"], item["metadata"]["name"]) for item in objects}
        if identities != allowed or len(objects) != len(allowed):
            raise OperationError("GIT_AUTHORITY_INVALID", "platform-root profile inventory differs from the fixed policy")
        # Match the reviewed ReleaseContract source revision produced by
        # unified_bundle.canonical without importing the delivery runtime.
        canonical = json.dumps(objects, sort_keys=True, separators=(",", ":")) + "\n"
        observed_digest = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
        if digest != observed_digest:
            raise OperationError("DIGEST_MISMATCH", "immutable digest differs from the reviewed main profile")
        plan = {"profile": profile, "digest": digest, "revision": revision,
                "objects": [f"{kind}/{namespace}/{name}" for kind, namespace, name in sorted(identities)]}
        expected = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if apply and plan_hash != expected:
            raise OperationError("PLAN_HASH_REQUIRED", "apply requires the exact preview planHash")
        manifest = yaml.safe_dump_all(objects, sort_keys=False)
        argv = ["apply", "--server-side", "--field-manager=re8ch-cloud-platform-platform-root",
                "--force-conflicts", "-f", "-", "-o", "name"]
        if not apply:
            argv.insert(1, "--dry-run=server")
        operation = self._kubectl(argv, stdin=manifest)
        if operation["exitCode"]:
            raise OperationError("PLATFORM_ROOT_ACCESS_FAILED", "bounded platform-root access apply failed", retryable=True)
        result = {**plan, "planHash": expected, "applied": apply,
                  "operationId": operation["operationId"], "auditRef": operation["auditRef"]}
        if apply:
            readback = self._kubectl(["get", "role", "main-tenant-runtime-ai-operations",
                                      "--namespace", "ai-operations", "-o", "json"])
            if readback["exitCode"]:
                raise OperationError("PLATFORM_ROOT_READBACK_FAILED", "bounded platform-root readback failed")
            live = self._json_stdout(readback)
            if live.get("rules") != objects[0].get("rules"):
                raise OperationError("PLATFORM_ROOT_READBACK_FAILED", "bounded platform-root readback differs")
            result["readbackVerified"] = True
        return result

    def kube_simple(self, resource: str, *, namespace: str | None = None, name: str | None = None,
                    labels: str | None = None, fields: str | None = None) -> dict[str, Any]:
        if resource not in {"nodes", "namespaces", "pods", "deployments", "services", "endpoints", "secrets"}:
            raise OperationError("RESOURCE_NOT_ALLOWED", resource)
        argv = ["get", resource]
        if name:
            argv.append(name)
        if namespace:
            argv += ["--namespace", namespace]
        if labels:
            argv += ["--selector", labels]
        if fields:
            argv += ["--field-selector", fields]
        argv += ["-o", "json"]
        result = self._kubectl(argv)
        parsed = self._json_stdout(result)
        if resource == "secrets":
            parsed = redact(parsed)
            for item in ([parsed] if isinstance(parsed, dict) and "items" not in parsed else parsed.get("items", [])):
                if isinstance(item, dict):
                    item.pop("data", None)
                    item.pop("stringData", None)
            # kubectl's raw JSON is part of the operation envelope for normal
            # resources. Secret reads must retain metadata only, even for admins.
            result = {**result, "stdout": "[SECRET_PAYLOAD_WITHHELD]", "stderr": ""}
        return {"result": parsed, "operation": result}

    def kube_resource(self, verb: str, resource: str, *, namespace: str | None = None,
                      name: str | None = None, manifest: dict[str, Any] | None = None,
                      resource_version: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        if verb not in {"get", "list", "watch", "apply", "patch", "delete"}:
            raise OperationError("VERB_NOT_ALLOWED", verb)
        # kubectl apply takes a manifest file, not a positional resource type.
        argv = [verb] if verb == "apply" else [verb, resource]
        if name and verb != "apply":
            argv.append(name)
        if namespace:
            argv += ["--namespace", namespace]
        stdin = None
        reviewed_takeover = False
        if resource_version and verb == "patch":
            if manifest is None:
                raise OperationError("MANIFEST_REQUIRED", "patch resourceVersion requires a manifest")
            metadata = dict(manifest.get("metadata") or {})
            if metadata.get("resourceVersion", resource_version) != resource_version:
                raise OperationError("RESOURCE_VERSION_CONFLICT", "manifest and argument resourceVersion differ")
            manifest = {**manifest, "metadata": {**metadata, "resourceVersion": resource_version}}
        if manifest is not None:
            manifest_kind = str(manifest.get("kind", "")).lower()
            secret_resource = kubernetes_resource_is(resource, "secret") or manifest_kind == "secret"
            secret_payload = secret_resource and any(key in manifest for key in {"data", "stringData"})
            if secret_payload or any(key in manifest for key in SECRET_KEYS - {"data", "stringData"}):
                raise OperationError("SECRET_VALUE_FORBIDDEN", "use a Credential Broker content reference")
            stdin = json.dumps(manifest)
            if verb == "apply":
                argv += ["--server-side", "--field-manager=re8ch-cloud-platform", "-f", "-"]
                if dry_run:
                    argv.append("--dry-run=server")
                reviewed_takeover = (reviewed_role_takeover_policy(manifest, self.cluster_ref)
                                     if kubernetes_resource_is(resource, "role") and
                                     (manifest.get("metadata") or {}).get("namespace") == namespace else None)
                if reviewed_takeover:
                    argv.append("--force-conflicts")
            elif verb == "patch":
                argv += ["--type=merge", "-p", stdin]
                stdin = None
        if resource_version and verb != "patch":
            argv += [f"--resource-version={resource_version}"]
        if verb in {"get", "list"}:
            argv += ["-o", "json"]
        if verb == "delete":
            # Deletion acceptance is distinct from finalizer/grace completion.
            # Waiting here races the runner deadline after a successful DELETE,
            # incorrectly inviting callers to replay an already accepted write.
            argv += ["--wait=false"]
        result = self._kubectl(argv, stdin=stdin)
        if verb == "apply" and manifest is not None and reviewed_takeover:
            result["fieldOwnershipTakeover"] = reviewed_takeover
        if verb == "delete" and result.get("exitCode") == 0:
            result.update(deletionAccepted=True, completionObserved=False)
        return result

    def project_platform_openoauth_credential(self, credential_ref: str, service: str, *, apply: bool = False,
                                              plan_hash: str = "") -> dict[str, Any]:
        """Project one brokered OpenOAuth credential to a fixed reviewed service Secret."""
        targets = {
            "litellm": ("llm-gateway", "litellm-gotrue-sso"),
            "harbor": ("harbor", "harbor-pg-identity-oauth"),
            "grafana": ("observability-system", "grafana-pg-identity-oauth"),
            "rendering": ("comfy-agent", "agent-rendering-openoauth"),
            "cloud-disk": ("cloud-disk", "cloud-disk-pg-identity-oauth"),
        }
        if service not in targets:
            raise OperationError("INVALID_ARGUMENT", "reviewed OpenOAuth service required")
        namespace, target_name = targets[service]
        matched = OPEN_OAUTH_REF.fullmatch(credential_ref)
        if not matched:
            raise OperationError("INVALID_CREDENTIAL_REFERENCE", "reviewed OpenOAuth credential reference required")
        client_id = matched.group(1)
        plan = {
            "credentialRef": credential_ref,
            "target": f"{namespace}/{target_name}",
            "fieldManager": f"re8ch-release/{service}-openoauth-credential",
        }
        expected = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if apply and plan_hash != expected:
            raise OperationError("PLAN_HASH_REQUIRED", "apply requires the exact preview planHash")

        source_name = f"oauth-{service}-{client_id}"
        source_result = self._kubectl(["get", "secret", source_name, "--namespace", "credential-broker", "-o", "json"])
        if source_result["exitCode"]:
            raise OperationError("CREDENTIAL_UNAVAILABLE", "brokered OpenOAuth credential is unavailable")
        try:
            source = json.loads(source_result["stdout"])
            labels = source["metadata"]["labels"]
            data = source["data"]
            if labels != {
                "credentials.re8ch.com/provider": "open-oauth",
                "credentials.re8ch.com/tenant": "re8ch",
                "credentials.re8ch.com/projection": target_name,
            } or set(data) != {"client-id", "client-secret"}:
                raise ValueError
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise OperationError("CREDENTIAL_INVALID", "brokered OpenOAuth credential contract is invalid") from exc

        result = {"applied": False, "planHash": expected, **plan}
        if not apply:
            return result
        manifest = {
            "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {
                "name": target_name, "namespace": namespace,
                "annotations": {"credentials.re8ch.com/content-ref": credential_ref},
            },
            "data": {"client-id": data["client-id"], "client-secret": data["client-secret"]},
        }
        operation = self._kubectl([
            "apply", "--server-side", f"--field-manager=re8ch-release/{service}-openoauth-credential",
            "--namespace", namespace, "-f", "-",
        ], stdin=json.dumps(manifest))
        if operation["exitCode"]:
            raise OperationError("CREDENTIAL_PROJECTION_FAILED", f"{service} OpenOAuth credential projection failed")
        return {**result, "applied": True, "operation": operation}

    def project_litellm_openoauth_credential(self, credential_ref: str, *, apply: bool = False,
                                             plan_hash: str = "") -> dict[str, Any]:
        return self.project_platform_openoauth_credential(credential_ref, "litellm", apply=apply, plan_hash=plan_hash)

    def project_agent_federation_webhook_credential(self, credential_ref: str, *, apply: bool = False,
                                                     plan_hash: str = "") -> dict[str, Any]:
        """Project the fixed tenant-brokered HMAC into the Agent Federation receiver."""
        return self._project_agent_federation_webhook_credential(
            credential_ref, AGENT_FEDERATION_WEBHOOK_CREDENTIAL_REF,
            "agent-federation-webhook-source", "agent-federation-webhook",
            "agent-federation-webhook-credential", apply=apply, plan_hash=plan_hash,
        )

    def project_agent_federation_collaboration_webhook_credential(
            self, credential_ref: str, *, apply: bool = False, plan_hash: str = "") -> dict[str, Any]:
        """Project the fixed tenant-brokered HMAC into the Collaboration App receiver."""
        return self._project_agent_federation_webhook_credential(
            credential_ref, AGENT_FEDERATION_COLLABORATION_WEBHOOK_CREDENTIAL_REF,
            "agent-federation-collaboration-webhook-source", "agent-federation-collaboration-webhook",
            "agent-federation-collaboration-webhook-credential", apply=apply, plan_hash=plan_hash,
        )

    def _project_agent_federation_webhook_credential(
            self, credential_ref: str, expected_ref: str, source_name: str, target_name: str,
            field_manager: str, *, apply: bool, plan_hash: str) -> dict[str, Any]:
        if credential_ref != expected_ref:
            raise OperationError("INVALID_CREDENTIAL_REFERENCE", "the fixed Agent Federation webhook credential is required")
        plan = {
            "credentialRef": credential_ref,
            "source": f"re8ch-default/{source_name}",
            "target": f"tenant-infrastructure/{target_name}",
            "fieldManager": f"re8ch-release/{field_manager}",
        }
        expected = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if apply and plan_hash != expected:
            raise OperationError("PLAN_HASH_REQUIRED", "apply requires the exact preview planHash")
        source_result = self._kubectl([
            "get", "secret", source_name, "--namespace", "re8ch-default", "-o", "json",
        ])
        if source_result["exitCode"]:
            raise OperationError("CREDENTIAL_UNAVAILABLE", "brokered Agent Federation webhook credential is unavailable")
        try:
            source = json.loads(source_result["stdout"])
            labels = source["metadata"]["labels"]
            data = source["data"]
            if (labels.get("tenancy.re8ch.com/managed-by") != "tenant-secret-broker" or
                    labels.get("tenancy.re8ch.com/tenant") != "re8ch" or set(data) != {"secret"}):
                raise ValueError
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise OperationError("CREDENTIAL_INVALID", "brokered Agent Federation webhook credential contract is invalid") from exc
        result = {"applied": False, "planHash": expected, **plan}
        if not apply:
            return result
        manifest = {
            "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {
                "name": target_name, "namespace": "tenant-infrastructure",
                "annotations": {"credentials.re8ch.com/content-ref": credential_ref},
            },
            "data": {"secret": data["secret"]},
        }
        operation = self._kubectl([
            "apply", "--server-side", f"--field-manager=re8ch-release/{field_manager}",
            "--namespace", "tenant-infrastructure", "-f", "-",
        ], stdin=json.dumps(manifest))
        if operation["exitCode"]:
            raise OperationError("CREDENTIAL_PROJECTION_FAILED", "Agent Federation webhook credential projection failed")
        return {**result, "applied": True, "operation": operation}

    def project_ledger_postgrest_credential(self, credential_ref: str, *, apply: bool = False,
                                             plan_hash: str = "") -> dict[str, Any]:
        """Project and verify the fixed Ledger PostgREST credential on domain-ex.

        The password crosses only kubectl stdout inside this process and SSH stdin.
        Neither the helper's captured output nor the Kubernetes Secret is returned.
        """
        matched = LEDGER_POSTGREST_CREDENTIAL_REF.fullmatch(credential_ref or "")
        if not matched:
            raise OperationError(
                "INVALID_CREDENTIAL_REFERENCE",
                "the fixed Ledger PostgREST broker reference is required",
            )
        operation_id = matched.group(1)
        plan = {
            "credentialRef": credential_ref,
            "source": f"credential-broker/ledger-postgrest-{operation_id}",
            "targetHost": "domain-ex",
            "configPath": "/etc/postgrest/ledger-api.conf",
            "service": "postgrest-ledger-api.service",
            "healthURL": "http://10.181.22.186:3014/",
            "helper": "/usr/local/libexec/re8ch-ai/re8ch-host-op ledger-postgrest-project",
        }
        expected = hashlib.sha256(
            json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        result = {
            "applied": False,
            "verified": False,
            "planHash": expected,
            **plan,
            "credentialMaterialReturned": False,
        }
        if not apply:
            return result
        if plan_hash != expected:
            raise OperationError("PLAN_HASH_REQUIRED", "apply requires the exact preview planHash")

        source_result = self._kubectl([
            "get", "secret", f"ledger-postgrest-{operation_id}",
            "--namespace", "credential-broker", "-o", "json",
        ])
        if source_result["exitCode"]:
            raise OperationError("CREDENTIAL_UNAVAILABLE", "brokered Ledger credential is unavailable")
        try:
            source = json.loads(source_result["stdout"])
            labels = source["metadata"]["labels"]
            data = source["data"]
            required_labels = {
                "credentials.re8ch.com/provider": "postgresql",
                "credentials.re8ch.com/database": "ledger",
                "credentials.re8ch.com/role": "ledger_pgrst",
                "credentials.re8ch.com/projection": "domain-ex-postgrest-ledger-api",
                "credentials.re8ch.com/state": "database-updated",
            }
            if any(labels.get(key) != value for key, value in required_labels.items()):
                raise ValueError
            if set(data) != {"password"}:
                raise ValueError
            password = base64.b64decode(data["password"], validate=True).decode("ascii")
            if not re.fullmatch(r"[A-Za-z0-9_-]{64}", password):
                raise ValueError
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OperationError(
                "CREDENTIAL_INVALID", "brokered Ledger credential contract is invalid"
            ) from exc

        helper = self.runner.run(
            self._ssh_argv("domain-ex", [
                "sudo", "/usr/local/libexec/re8ch-ai/re8ch-host-op",
                "ledger-postgrest-project",
            ]),
            target="domain-ex/ledger-postgrest",
            timeout=60,
            stdin=password + "\n",
        )
        if helper["exitCode"]:
            raise OperationError(
                "LEDGER_POSTGREST_RECOVERY_INCOMPLETE",
                "fixed Ledger PostgREST projection or verification failed",
                retryable=True,
            )
        try:
            observed = json.loads(helper["stdout"])
            if observed != {
                "status": "verified",
                "configPath": "/etc/postgrest/ledger-api.conf",
                "service": "postgrest-ledger-api.service",
                "freshLoginVerified": True,
                "httpStatus": 200,
                "pgrst002": False,
            }:
                raise ValueError
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise OperationError(
                "LEDGER_POSTGREST_VERIFICATION_INVALID",
                "fixed Ledger PostgREST helper returned invalid verification metadata",
            ) from exc
        return {
            **result,
            "applied": True,
            "verified": True,
            "freshLoginVerified": True,
            "httpStatus": 200,
            "pgrst002": False,
            "operationId": helper["operationId"],
            "auditRef": helper["auditRef"],
        }

    def _harbor_secret(self, name: str, key: str) -> str:
        response = self._kubectl(["get", "secret", name, "--namespace", "harbor", "-o", "json"])
        if response["exitCode"]:
            raise OperationError("CREDENTIAL_UNAVAILABLE", f"required Harbor credential {name} is unavailable")
        try:
            return base64.b64decode(json.loads(response["stdout"])["data"][key], validate=True).decode()
        except (KeyError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OperationError("CREDENTIAL_INVALID", f"required Harbor credential {name} is invalid") from exc

    def reconcile_harbor_openoauth(self, *, apply: bool = False, plan_hash: str = "") -> dict[str, Any]:
        """Switch Harbor web authentication to the fixed pg-identity OIDC client."""
        plan = {
            "target": "https://registry.re8ch.com/api/v2.0/configurations",
            "authMode": "oidc_auth", "primaryAuthMode": True, "provider": "RE8CH User Hub",
            "issuer": "https://db-rw.re8ch.com/auth/v1",
            "scope": "openid,profile,email,offline_access", "userClaim": "email", "autoOnboard": True,
            "localRecoveryPath": "https://registry.re8ch.com/account/sign-in",
        }
        expected = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if apply and plan_hash != expected:
            raise OperationError("PLAN_HASH_REQUIRED", "apply requires the exact preview planHash")
        result = {"applied": False, "planHash": expected, "plan": plan}
        if not apply:
            return result

        admin_password = self._harbor_secret("harbor-core-env", "HARBOR_ADMIN_PASSWORD")
        client_id = self._harbor_secret("harbor-pg-identity-oauth", "client-id")
        client_secret = self._harbor_secret("harbor-pg-identity-oauth", "client-secret")
        payload = {
            "auth_mode": "oidc_auth", "primary_auth_mode": True,
            "oidc_name": "RE8CH User Hub", "oidc_endpoint": "https://db-rw.re8ch.com/auth/v1",
            "oidc_client_id": client_id, "oidc_client_secret": client_secret,
            "oidc_scope": "openid,profile,email,offline_access", "oidc_user_claim": "email",
            "oidc_verify_cert": True, "oidc_auto_onboard": True, "oidc_logout": True,
        }
        authorization = "Basic " + base64.b64encode(f"admin:{admin_password}".encode()).decode()
        headers = {"Authorization": authorization, "Accept": "application/json", "Content-Type": "application/json"}
        try:
            request = urllib.request.Request(plan["target"], data=json.dumps(payload).encode(), method="PUT", headers=headers)
            with urllib.request.urlopen(request, timeout=30) as response:
                if response.status not in {200, 201}:
                    raise OperationError("HARBOR_OAUTH_RECONCILE_FAILED", "Harbor rejected the reviewed OIDC configuration")
            verify = urllib.request.Request(plan["target"], headers=headers)
            with urllib.request.urlopen(verify, timeout=30) as response:
                observed = json.load(response)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OperationError("HARBOR_OAUTH_RECONCILE_FAILED", "Harbor OIDC reconciliation failed", retryable=True) from exc
        required = {
            "auth_mode": "oidc_auth", "primary_auth_mode": True, "oidc_name": "RE8CH User Hub",
            "oidc_endpoint": "https://db-rw.re8ch.com/auth/v1", "oidc_client_id": client_id,
            "oidc_scope": "openid,profile,email,offline_access", "oidc_user_claim": "email",
            "oidc_verify_cert": True, "oidc_auto_onboard": True,
        }
        if any((observed.get(key) or {}).get("value") != value for key, value in required.items()):
            raise OperationError("HARBOR_OAUTH_VERIFY_FAILED", "Harbor did not retain the reviewed OIDC configuration")
        return {**result, "applied": True, "verified": True}

    def _harbor_sql(self, sql: str) -> str:
        result = self._kubectl([
            "exec", "-i", "deployment/harbor-postgresql", "--namespace", "harbor", "--",
            "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "registry", "-A", "-t", "-f", "-",
        ], stdin=sql)
        if result["exitCode"]:
            raise OperationError("HARBOR_IDENTITY_MIGRATION_FAILED", "Harbor identity database operation failed")
        return result["stdout"].strip()

    def _harbor_identity_inventory(self) -> dict[str, int]:
        sql = """
SELECT json_build_object(
  'activeNonAdminUsers', (SELECT count(*) FROM harbor_user WHERE deleted=false AND sysadmin_flag=false),
  'projectMemberships', (SELECT count(*) FROM project_member WHERE entity_type='u'),
  'nonAdminProjectMemberships', (
    SELECT count(*) FROM project_member pm JOIN harbor_user hu ON hu.user_id=pm.entity_id
    WHERE pm.entity_type='u' AND hu.deleted=false AND hu.sysadmin_flag=false
  ),
  'oidcUsers', (SELECT count(*) FROM oidc_user)
)::text
""".strip()
        try:
            value = json.loads(self._harbor_sql(sql))
            return {key: int(value[key]) for key in (
                "activeNonAdminUsers", "projectMemberships", "nonAdminProjectMemberships", "oidcUsers")}
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise OperationError("HARBOR_IDENTITY_INVENTORY_INVALID", "Harbor identity inventory is invalid") from exc

    @staticmethod
    def _normalize_harbor_identity_bindings(bindings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(bindings, list) or len(bindings) != 4:
            raise OperationError("INVALID_ARGUMENT", "exactly four verified Harbor identity bindings are required")
        normalized = []
        user_ids, subjects = set(), set()
        for item in bindings:
            if not isinstance(item, dict) or set(item) - {"userId", "subject", "credentialRef"}:
                raise OperationError("INVALID_ARGUMENT", "Harbor identity binding fields are invalid")
            user_id, subject = item.get("userId"), item.get("subject")
            credential_ref = item.get("credentialRef", "")
            if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 1:
                raise OperationError("INVALID_ARGUMENT", "Harbor identity userId must identify a non-admin user")
            if not isinstance(subject, str) or not UUID.fullmatch(subject):
                raise OperationError("INVALID_ARGUMENT", "Harbor identity subject must be a canonical UUID")
            if credential_ref and (not isinstance(credential_ref, str) or not HARBOR_CREDENTIAL_REF.fullmatch(credential_ref)):
                raise OperationError("INVALID_ARGUMENT", "Harbor credentialRef is invalid")
            if user_id in user_ids or subject in subjects:
                raise OperationError("INVALID_ARGUMENT", "Harbor identity bindings must be one-to-one")
            user_ids.add(user_id)
            subjects.add(subject)
            normalized.append({"userId": user_id, "subject": subject, **({"credentialRef": credential_ref} if credential_ref else {})})
        return sorted(normalized, key=lambda item: item["userId"])

    def _harbor_bound_users(self, bindings: list[dict[str, Any]]) -> tuple[dict[int, str], dict[int, str]]:
        ids = ",".join(str(item["userId"]) for item in bindings)
        users = {}
        for line in self._harbor_sql(
            f"SELECT user_id,username FROM harbor_user WHERE deleted=false AND sysadmin_flag=false AND user_id IN ({ids}) ORDER BY user_id"
        ).splitlines():
            if line:
                user_id, username = line.split("|", 1)
                users[int(user_id)] = username
        existing = {}
        for line in self._harbor_sql(
            f"SELECT user_id,subiss FROM oidc_user WHERE user_id IN ({ids}) ORDER BY user_id"
        ).splitlines():
            if line:
                user_id, subiss = line.split("|", 1)
                existing[int(user_id)] = subiss
        return users, existing

    def _harbor_oidc_secret(self, binding: dict[str, Any], username: str) -> str:
        credential_ref = binding.get("credentialRef")
        if not credential_ref:
            return base64.b64encode(secrets.token_bytes(32)).decode()
        match = HARBOR_CREDENTIAL_REF.fullmatch(credential_ref)
        tenant, credential_id = match.groups()
        result = self._kubectl(["get", "secret", "harbor-" + credential_id, "--namespace", "credential-broker", "-o", "json"])
        if result["exitCode"]:
            raise OperationError("CREDENTIAL_UNAVAILABLE", "managed Harbor credential is unavailable")
        try:
            secret = json.loads(result["stdout"])
            labels, data = secret["metadata"]["labels"], secret["data"]
            secret_username = base64.b64decode(data["username"], validate=True).decode()
            encoded_password = data["password"]
            base64.b64decode(encoded_password, validate=True)
            if (labels.get("credentials.re8ch.com/provider") != "harbor"
                    or labels.get("credentials.re8ch.com/tenant") != tenant
                    or labels.get("credentials.re8ch.com/type") != "human"
                    or secret_username != username):
                raise ValueError
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OperationError("CREDENTIAL_INVALID", "managed Harbor credential contract is invalid") from exc
        return encoded_password

    def migrate_harbor_openoauth_identities(self, bindings: list[dict[str, Any]], *, apply: bool = False,
                                            plan_hash: str = "") -> dict[str, Any]:
        """Bind verified pg-identity subjects to existing Harbor IDs and switch OIDC without rewriting memberships."""
        bindings = self._normalize_harbor_identity_bindings(bindings)
        inventory = self._harbor_identity_inventory()
        if inventory["activeNonAdminUsers"] != 18 or inventory["projectMemberships"] != 52 or inventory["nonAdminProjectMemberships"] != 18:
            raise OperationError("HARBOR_IDENTITY_INVENTORY_CHANGED", "Harbor users or project memberships changed; review a new migration")
        users, existing = self._harbor_bound_users(bindings)
        if set(users) != {item["userId"] for item in bindings}:
            raise OperationError("HARBOR_IDENTITY_BINDING_INVALID", "a reviewed Harbor user is absent or inactive")
        desired = {item["userId"]: item["subject"] + HARBOR_OIDC_ISSUER for item in bindings}
        if any(existing.get(user_id) not in {None, subiss} for user_id, subiss in desired.items()):
            raise OperationError("HARBOR_IDENTITY_BINDING_CONFLICT", "an existing Harbor OIDC identity differs from the reviewed subject")
        if inventory["oidcUsers"] not in {0, 4} or (inventory["oidcUsers"] == 4 and existing != desired):
            raise OperationError("HARBOR_IDENTITY_BINDING_CONFLICT", "Harbor contains an unreviewed OIDC identity binding")
        plan = {
            "target": "harbor/registry", "issuer": HARBOR_OIDC_ISSUER,
            "identityBindings": bindings,
            "activeNonAdminUsers": 18, "boundUsers": 4, "preservedUnboundUsers": 14,
            "projectMemberships": 52, "nonAdminProjectMemberships": 18,
            "membershipMutation": False, "localAdministratorRecovery": True,
        }
        expected = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        result = {"applied": False, "planHash": expected, "plan": plan}
        if not apply:
            return result
        if plan_hash != expected:
            raise OperationError("PLAN_HASH_REQUIRED", "apply requires the exact preview planHash")

        active_ids_text = self._harbor_sql(
            "SELECT string_agg(user_id::text,',' ORDER BY user_id) FROM harbor_user WHERE deleted=false AND sysadmin_flag=false"
        )
        if not re.fullmatch(r"[0-9]+(?:,[0-9]+){17}", active_ids_text):
            raise OperationError("HARBOR_IDENTITY_INVENTORY_CHANGED", "Harbor active user set changed during migration")

        created = [item for item in bindings if item["userId"] not in existing]
        if created:
            values = []
            for item in created:
                encoded_secret = self._harbor_oidc_secret(item, users[item["userId"]])
                if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", encoded_secret):
                    raise OperationError("CREDENTIAL_INVALID", "managed Harbor credential encoding is invalid")
                values.append(
                    f"({item['userId']},'{encoded_secret}','{desired[item['userId']]}',current_timestamp,current_timestamp)"
                )
            self._harbor_sql(
                "INSERT INTO oidc_user (user_id,secret,subiss,creation_time,update_time) VALUES " + ",".join(values)
            )

        compensation_error = None
        migration_error = None
        try:
            self._harbor_sql("UPDATE harbor_user SET deleted=true WHERE deleted=false AND sysadmin_flag=false")
            preview = self.reconcile_harbor_openoauth()
            self.reconcile_harbor_openoauth(apply=True, plan_hash=preview["planHash"])
        except Exception as exc:
            migration_error = exc
            try:
                admin_password = self._harbor_secret("harbor-core-env", "HARBOR_ADMIN_PASSWORD")
                authorization = "Basic " + base64.b64encode(f"admin:{admin_password}".encode()).decode()
                request = urllib.request.Request(
                    "https://registry.re8ch.com/api/v2.0/configurations",
                    data=json.dumps({"auth_mode": "db_auth", "primary_auth_mode": True}).encode(), method="PUT",
                    headers={"Authorization": authorization, "Accept": "application/json", "Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=30) as response:
                    if response.status not in {200, 201}:
                        raise RuntimeError
                if created:
                    created_ids = ",".join(str(item["userId"]) for item in created)
                    self._harbor_sql(f"DELETE FROM oidc_user WHERE user_id IN ({created_ids})")
            except Exception as exc2:
                compensation_error = exc2
        finally:
            self._harbor_sql(f"UPDATE harbor_user SET deleted=false WHERE user_id IN ({active_ids_text})")
        if compensation_error:
            raise OperationError("HARBOR_IDENTITY_COMPENSATION_FAILED", "Harbor identity migration compensation failed") from compensation_error
        if migration_error:
            raise migration_error

        verified = self._harbor_identity_inventory()
        _, observed = self._harbor_bound_users(bindings)
        if (verified != {"activeNonAdminUsers": 18, "projectMemberships": 52,
                        "nonAdminProjectMemberships": 18, "oidcUsers": 4} or observed != desired):
            raise OperationError("HARBOR_IDENTITY_VERIFY_FAILED", "Harbor identity or membership verification failed")
        return {**result, "applied": True, "verified": True,
                "activeNonAdminUsers": 18, "oidcUsers": 4, "projectMemberships": 52}

    def ensure_webmail_session_secret(self, *, apply: bool = False) -> dict[str, Any]:
        """Create the reviewed system credential without accepting or returning values."""
        target = {"namespace": "mail-system", "name": "stalwart-webmail-session",
                  "keys": ["session-secret"], "applied": False}
        if not apply:
            return target
        # The subprocess emits only presence, never credential bytes. Fail closed
        # on errors and preserve existing credentials (including concurrent creates).
        def exists() -> bool:
            result = self._kubectl([
                "get", "secret", target["name"], "-n", target["namespace"],
                "--ignore-not-found", "-o",
                'go-template={{if index .data "session-secret"}}present{{else}}invalid{{end}}',
            ])
            if result["exitCode"]:
                raise OperationError("CREDENTIAL_STATUS_FAILED", "cannot check Webmail credential")
            status = result["stdout"].strip()
            if status not in {"", "present"}:
                raise OperationError("CREDENTIAL_INVALID", "existing Webmail Secret lacks session-secret; refusing rotation")
            return status == "present"

        if exists():
            return {**target, "applied": True, "created": False}
        manifest = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                    "metadata": {"name": target["name"], "namespace": target["namespace"]},
                    "stringData": {"session-secret": secrets.token_hex(32)}}
        result = self._kubectl(["create", "-f", "-", "-o", "name"], stdin=json.dumps(manifest))
        # Never return raw subprocess errors: API validation errors can echo input.
        if result["exitCode"]:
            if exists():
                return {**target, "applied": True, "created": False}
            raise OperationError("CREDENTIAL_CREATE_FAILED", "Webmail credential creation failed")
        if not exists():
            raise OperationError("CREDENTIAL_VERIFY_FAILED", "Webmail credential was not observed after creation")
        return {**target, "applied": True, "created": True,
                "operationId": result["operationId"], "auditRef": result["auditRef"]}

    def kube_events(self, *, namespace: str | None = None, involved_object: str | None = None,
                    reason: str | None = None, event_type: str | None = None, watch: bool = False) -> dict[str, Any]:
        argv = ["get", "events", "--sort-by=.metadata.creationTimestamp", "-o", "json"]
        if namespace:
            argv += ["--namespace", namespace]
        selectors = []
        if involved_object:
            selectors.append(f"involvedObject.name={involved_object}")
        if reason:
            selectors.append(f"reason={reason}")
        if event_type:
            selectors.append(f"type={event_type}")
        if selectors:
            argv += ["--field-selector", ",".join(selectors)]
        if watch:
            argv += ["--watch-only"]
        return self._kubectl(argv)

    def _plugin_http_get(self, path: str) -> dict[str, Any]:
        from plugin_http_transport import get
        return get(self.kubeconfig, path)

    def _plugin_http_request(self, method: str, path: str, body: bytes | None = None, content_type: str = "application/json") -> dict[str, Any]:
        from plugin_http_transport import request
        if method not in {"GET", "HEAD"}:
            try:
                desired = json.loads(body) if body else {}
                assert_platform_writable(desired)
                target = path.split("?", 1)[0]
                if method == "POST":
                    name = (desired.get("metadata") or {}).get("name")
                    if not name or "/" in name:
                        raise NetworkProductOwned("native creation requires a named ownership target")
                    target += "/" + name
                target = named_api_path(target)
                observed = self._plugin_http_get(target)
                if observed["status"] == 200:
                    check_live_ownership(json.loads(observed["body"]), self._network_owner_read)
                elif observed["status"] != 404:
                    raise NetworkProductOwned("ownership preflight unavailable; refusing native write")
            except (ValueError, TypeError) as error:
                raise OperationError("NETWORK_PRODUCT_OWNS_RESOURCE", str(error) if isinstance(error, NetworkProductOwned) else "ownership preflight invalid; refusing native write") from None
        return request(self.kubeconfig, method, path, body, content_type)

    def _guarded_authentication_config_cas(self, configmap: dict[str, Any], reconciler: dict[str, Any], apply: bool) -> dict[str, Any]:
        """Replace the reviewed authentication values with a compare-and-swap Update.

        Server-side apply without force cannot take values that legacy Update
        managers own. Only Update owners are displaced; an Apply owner other than
        this tool still conflicts. The test operations bind the write to the exact
        object, revision and value that were read, so a concurrent writer fails it.
        """
        name, namespace = configmap["metadata"]["name"], configmap["metadata"]["namespace"]
        key, annotation = "dex-dual-issuer-authentication.yaml", "gitops.re8ch.com/revision"
        read = self._kubectl(["get", "configmap", name, "-n", namespace, "--show-managed-fields", "-o", "json"])
        if read["exitCode"]:
            return read
        try:
            live = json.loads(read["stdout"])
        except (json.JSONDecodeError, KeyError) as exc:
            raise OperationError("AUTH_CONFIG_RECONCILE_FAILED", "authentication ConfigMap read-back is invalid") from exc
        metadata = live.get("metadata", {})
        for entry in metadata.get("managedFields", []):
            owns_data = f"f:{key}" in ((entry.get("fieldsV1") or {}).get("f:data") or {})
            if owns_data and entry.get("operation") != "Update" and entry.get("manager") != "re8ch-auth-config-self-service":
                raise OperationError("AUTH_CONFIG_OWNERSHIP_CONFLICT", "another server-side apply manager owns the authentication config")
        annotations = metadata.get("annotations") or {}
        path = "/metadata/annotations/" + annotation.replace("~", "~0").replace("/", "~1")
        patch = [
            {"op": "test", "path": "/metadata/uid", "value": metadata.get("uid")},
            {"op": "test", "path": "/metadata/resourceVersion", "value": metadata.get("resourceVersion")},
            {"op": "test", "path": "/data/" + key, "value": (live.get("data") or {}).get(key)},
        ]
        if annotation in annotations:
            patch.append({"op": "test", "path": path, "value": annotations[annotation]})
            patch.append({"op": "replace", "path": path, "value": configmap["metadata"]["annotations"][annotation]})
        else:
            patch.append({"op": "add", "path": path, "value": configmap["metadata"]["annotations"][annotation]})
        patch.append({"op": "replace", "path": "/data/" + key, "value": configmap["data"][key]})
        dry_run = [] if apply else ["--dry-run=server"]
        operation = self._kubectl(["apply", "--server-side", *dry_run, "--field-manager=re8ch-auth-config-self-service", "-f", "-", "-o", "name"],
                                  stdin=yaml.safe_dump(reconciler, sort_keys=False))
        if operation["exitCode"]:
            return operation
        return self._kubectl(["patch", "configmap", name, "-n", namespace, "--type=json", *dry_run,
                              "--field-manager=re8ch-auth-config-self-service", "-p", json.dumps(patch, separators=(",", ":")), "-o", "name"])

    def _kubectl(self, argv: list[str], stdin: str | None = None) -> dict[str, Any]:
        return self.kubectl_exec(argv, stdin=stdin)

    def _ssh_argv(self, target: str, remote_argv: list[str]) -> list[str]:
        spec = self.inventory.get(target)["spec"]
        address = spec.get("address", target)
        # OpenSSH joins command arguments before the remote shell parses them.
        # POSIX quoting preserves argv, including scripts and literal metacharacters.
        # Windows hosts retain their native command-line parsing.
        command = remote_argv if "windows-host" in spec.get("capabilities", []) else [shlex.join(remote_argv)]
        return ["ssh", "-F", self.ssh_config, "--", address, *command]

    @staticmethod
    def _json_stdout(result: dict[str, Any]) -> Any:
        try:
            return redact(json.loads(result["stdout"]))
        except (json.JSONDecodeError, KeyError):
            return None
