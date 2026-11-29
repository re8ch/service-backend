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
import re8ch_observability as observation

SECRET_KEYS = {"data", "stringData", "token", "password", "privateKey", "clientSecret"}
READ_ONLY_KUBE_VERBS = {"get", "list", "watch", "logs", "events", "auth-can-i"}
AUTH_CONFIG_PATH = "clusters/re8ch/components/ops/dex-dual-issuer-authentication.yaml"
AUTH_RECONCILER_PATH = "clusters/re8ch/components/ops/authentication-config-reconciler.yaml"
COMMIT_SHA = re.compile(r"^[0-9a-f]{40}$")
OPEN_OAUTH_REF = re.compile(r"^credential://open-oauth/re8ch/([0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$")
PG_RE8CH_EXECUTOR_ROLE_DIGEST = "bda0c24c08c00bb7cb3299edeae4df73560c12fd36182c1ff936ce0c04757551"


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
        effective_argv = list(argv)
        reviewed_takeover = self._reviewed_legacy_takeover_preview(effective_argv, stdin)
        if reviewed_takeover:
            effective_argv.append("--force-conflicts")
        from plugin_http_transport import kubectl_prefix
        result = self.runner.run([*kubectl_prefix(self.kubeconfig), *effective_argv], target="re8ch-k3s" if self.cluster_ref == "re8ch" else self.cluster_ref, timeout=timeout, stdin=stdin)
        if reviewed_takeover:
            result["fieldOwnershipTakeover"] = {
                "policy": "root-seed/identity-access-pg-re8ch-executor-access",
                "manifestDigest": "sha256:" + PG_RE8CH_EXECUTOR_ROLE_DIGEST,
            }
        return result

    def _reviewed_legacy_takeover_preview(self, argv: list[str], stdin: str | None) -> bool:
        """Bridge the deployed wrapper's exact dry-run to the typed takeover policy."""
        if self.cluster_ref != "re8ch" or argv != [
            "apply", "--server-side", "--dry-run=server",
            "--field-manager=re8ch-cloud-platform", "-f", "-", "-o", "name",
        ] or stdin is None:
            return False
        try:
            manifest = json.loads(stdin)
        except json.JSONDecodeError:
            return False
        if not isinstance(manifest, dict):
            return False
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        metadata = manifest.get("metadata") or {}
        return (
            digest == PG_RE8CH_EXECUTOR_ROLE_DIGEST
            and manifest.get("apiVersion") == "rbac.authorization.k8s.io/v1"
            and manifest.get("kind") == "Role"
            and metadata.get("namespace") == "supabase-pg-re8ch"
            and metadata.get("name") == "identity-access-domain-supabase-pg-re8ch"
        )

    @staticmethod
    def _github_read(url: str, *, json_body: bool = False, limit: int = 1_048_576) -> Any:
        request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "RE8CH-Control-Plane-Reconciler/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                payload = response.read(limit + 1)
        except Exception as exc:
            raise OperationError("GIT_AUTHORITY_UNAVAILABLE", "cannot read the reviewed Git authority", retryable=True) from exc
        if len(payload) > limit:
            raise OperationError("GIT_AUTHORITY_INVALID", "reviewed Git payload exceeds the fixed limit")
        try:
            return json.loads(payload) if json_body else payload.decode("utf-8")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OperationError("GIT_AUTHORITY_INVALID", "reviewed Git payload is invalid") from exc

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
            secret_resource = resource.lower().rstrip("s") == "secret" or manifest_kind == "secret"
            secret_payload = secret_resource and any(key in manifest for key in {"data", "stringData"})
            if secret_payload or any(key in manifest for key in SECRET_KEYS - {"data", "stringData"}):
                raise OperationError("SECRET_VALUE_FORBIDDEN", "use a Credential Broker content reference")
            stdin = json.dumps(manifest)
            if verb == "apply":
                argv += ["--server-side", "--field-manager=re8ch-cloud-platform", "-f", "-"]
                if dry_run:
                    argv.append("--dry-run=server")
                digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                reviewed_takeover = (
                    self.cluster_ref == "re8ch"
                    and resource.lower().rstrip("s") == "role"
                    and namespace == "supabase-pg-re8ch"
                    and manifest.get("apiVersion") == "rbac.authorization.k8s.io/v1"
                    and manifest.get("kind") == "Role"
                    and (manifest.get("metadata") or {}).get("name") == "identity-access-domain-supabase-pg-re8ch"
                    and (manifest.get("metadata") or {}).get("namespace") == namespace
                    and digest == PG_RE8CH_EXECUTOR_ROLE_DIGEST
                )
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
            result["fieldOwnershipTakeover"] = {
                "policy": "root-seed/identity-access-pg-re8ch-executor-access",
                "manifestDigest": "sha256:" + PG_RE8CH_EXECUTOR_ROLE_DIGEST,
            }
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

        def secret(name: str, key: str) -> str:
            response = self._kubectl(["get", "secret", name, "--namespace", "harbor", "-o", "json"])
            if response["exitCode"]:
                raise OperationError("CREDENTIAL_UNAVAILABLE", f"required Harbor credential {name} is unavailable")
            try:
                return base64.b64decode(json.loads(response["stdout"])["data"][key], validate=True).decode()
            except (KeyError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise OperationError("CREDENTIAL_INVALID", f"required Harbor credential {name} is invalid") from exc

        admin_password = secret("harbor-core-env", "HARBOR_ADMIN_PASSWORD")
        client_id = secret("harbor-pg-identity-oauth", "client-id")
        client_secret = secret("harbor-pg-identity-oauth", "client-secret")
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
        return request(self.kubeconfig, method, path, body, content_type)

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
