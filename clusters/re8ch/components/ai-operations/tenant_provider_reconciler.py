#!/usr/bin/env python3
"""Reconcile tenant Harbor and Grafana access from granted service instances."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

import tenant_control_controller as control
from grafana_exploration import tenant_config
from harbor_integration import HarborClient, HarborError, LEGACY_BUILD, ROBOT_ACCESS, desired_tenant

LOG = logging.getLogger("tenant-provider-reconciler")
HARBOR_URL = os.getenv("HARBOR_URL", "https://registry.re8ch.com")
GRAFANA_URL = os.getenv("GRAFANA_URL", "https://grafana.service.re8ch.com/grafana")
GRAFANA_ADMIN_URL = os.getenv("GRAFANA_ADMIN_URL", "http://re8ch-grafana.observability-system.svc.cluster.local:3000")
METRICS_AUTH_URL = "http://vmauth-tenant-metrics.observability-system.svc.cluster.local:8427"
METRICS_VMSELECT_URL = "http://vmselect-re8ch-metrics.observability-system.svc.cluster.local:8481/select/0/prometheus/"
VMUSER_API = "apis/operator.victoriametrics.com/v1beta1"
METRICS_PATHS = [r"/api/v1/(query|query_range|labels|label/[^/]+/values|series|metadata|status/buildinfo)"]
IDENTITY_REST_URL = os.getenv("IDENTITY_REST_URL", "http://supabase-identity-rest.supabase-identity.svc:3000")
IDENTITY_OAUTH_ISSUER = "https://db-rw.re8ch.com/auth/v1"
CUBE_API_URL = os.getenv("CUBE_API_URL", "http://cube-recovery-api.cube-trial.svc.cluster.local:3000")
CUBE_TEMPLATE_ID = os.getenv("CUBE_TEMPLATE_ID", "tpl-0a3c5cfb6f2847b881b24668")
STALWART_PUBLIC_URL = os.getenv("STALWART_PUBLIC_URL", "https://id.re8ch.com")
STALWART_APP_PASSWORD_TTL_DAYS = 90
STALWART_APP_PASSWORD_ROTATE_DAYS = 14
STALWART_APP_PASSWORD_PERMISSIONS = {
    name: True for name in (
        "authenticate", "emailReceive", "emailSend", "jmapEmailCreate", "jmapEmailGet",
        "jmapEmailQuery", "jmapEmailSubmissionCreate", "jmapEmailSubmissionGet",
        "jmapEmailUpdate", "jmapIdentityGet", "jmapMailboxGet", "jmapThreadGet",
    )
}


class IdentityStore:
    """Use Supabase identity's native PostgREST RPCs for user binding and config."""

    def __init__(self, base_url: str, service_key: str, opener=urllib.request.urlopen):
        if not service_key:
            raise RuntimeError("Supabase identity service credential is unavailable")
        self.base_url = base_url.rstrip("/")
        self.service_key = service_key
        self.opener = opener

    def rpc(self, name: str, payload: dict[str, Any]) -> Any:
        request = urllib.request.Request(
            f"{self.base_url}/rpc/{name}",
            data=json.dumps(payload, separators=(",", ":")).encode(),
            method="POST",
            headers={"Authorization": f"Bearer {self.service_key}", "Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with self.opener(request, timeout=20) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Supabase identity RPC returned HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError("Supabase identity RPC is unreachable") from exc
        return json.loads(body) if body else None

    def human_email(self, tenant: str, identity_user: str) -> str:
        rows = self.rpc("resolve_tenant_service_user", {"p_tenant_ref": tenant, "p_user_id": identity_user})
        if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("user_id") != identity_user:
            raise PermissionError("Supabase user is not an active member of the tenant")
        email = str(rows[0].get("email") or "")
        if not email or "@" not in email:
            raise PermissionError("Supabase user has no usable email")
        return email

    def record(self, instance: dict[str, Any], access: dict[str, Any] | None, phase: str) -> None:
        spec, meta = instance["spec"], instance["metadata"]
        access = access or {}
        provider_ref = str(access.get("project") or access.get("organizationId") or "")
        observed = {key: value for key, value in access.items() if key not in {"humanCredentialRef", "credentialMaterialReturned"}}
        self.rpc("upsert_tenant_service_config", {
            "p_tenant_ref": spec["tenantRef"], "p_service_class": spec["serviceClass"],
            "p_instance_uid": meta["uid"], "p_instance_name": meta["name"],
            "p_identity_user_id": spec["parameters"]["identityUserRef"],
            "p_provider_user_id": str(access.get("humanLogin") or ""),
            "p_provider_resource_ref": provider_ref, "p_desired_config": spec["parameters"],
            "p_observed_config": observed, "p_credential_ref": access.get("humanCredentialRef"),
            "p_lifecycle": spec["lifecycle"], "p_observed_phase": phase,
            "p_observed_generation": int(meta.get("generation", 1)),
        })


def identity_store() -> IdentityStore:
    return IdentityStore(IDENTITY_REST_URL, os.getenv("IDENTITY_SERVICE_KEY", ""))


def secret_value(kube, namespace: str, name: str, key: str) -> str:
    value = kube.get("secrets", name, namespace, "api/v1")
    encoded = (value.get("data") or {}).get(key)
    if not encoded:
        raise RuntimeError("provider credential is unavailable")
    return base64.b64decode(encoded).decode()


def unavailable_sandbox_access(instance: dict[str, Any]) -> dict[str, Any]:
    # Keep the provider ID for adoption, cleanup and credential revocation. An
    # old successful observation is not a currently consumable capability.
    access = dict((instance.get("status") or {}).get("access") or {})
    access.update(accessRef=None, providerState="unknown", consumable=False)
    return access


def admit_sandbox_resume(kube, instance: dict[str, Any], key: str) -> None:
    meta, spec = instance["metadata"], instance["spec"]
    version = meta.get("resourceVersion")
    if not version:
        raise RuntimeError("CubeSandbox resume requires a versioned instance")
    path = f"/apis/{control.GROUP}/{control.VERSION}/namespaces/{meta['namespace']}/tenantserviceinstances/{meta['name']}/status"
    admitted = kube.request("PATCH", path, {
        "metadata": {"resourceVersion": version},
        "status": {"phase": "Provisioning", "resumeAttemptKey": key,
                   "access": unavailable_sandbox_access(instance),
                   "conditions": [control.condition("Ready", False, "CheckpointResumeAdmitted")]},
    }, "application/merge-patch+json")
    current_meta = admitted.get("metadata") or {}
    if (current_meta.get("uid") != meta["uid"] or admitted.get("spec") != spec
            or (current_meta.get("annotations") or {}).get("tenancy.re8ch.com/last-operation-key") != key
            or (admitted.get("status") or {}).get("resumeAttemptKey") != key):
        raise RuntimeError("CubeSandbox resume admission could not be verified")


class CubeSandboxAdmin:
    """Bounded CubeAPI client; Cube owns scheduling, isolation and snapshots."""

    def __init__(self, base_url: str, api_key: str, opener=urllib.request.urlopen):
        if not api_key:
            raise RuntimeError("CubeSandbox provider credential is unavailable")
        self.base_url, self.api_key, self.opener = base_url.rstrip("/"), api_key, opener

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        request = urllib.request.Request(self.base_url + path, data=data, method=method,
            headers={"X-API-Key": self.api_key, "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with self.opener(request, timeout=90) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise RuntimeError(f"CubeAPI returned HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError("CubeAPI is unreachable") from exc
        return json.loads(raw) if raw else {}

    def list(self) -> list[dict[str, Any]]:
        value = self.request("GET", "/v2/sandboxes")
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            for key in ("sandboxes", "items"):
                if isinstance(value.get(key), list):
                    return value[key]
        raise RuntimeError("CubeAPI returned an invalid sandbox list")

    def ensure(self, instance: dict[str, Any], before_resume=None) -> dict[str, Any]:
        meta, spec = instance["metadata"], instance["spec"]
        prior_id = str((((instance.get("status") or {}).get("access") or {}).get("providerSandboxId") or ""))
        candidates = self.list()
        sandbox = next((item for item in candidates if item.get("sandboxID") == prior_id), None) if prior_id else None
        def owned(item):
            owner = item.get("metadata") or {}
            return owner.get("re8ch.instance_uid") == meta["uid"] and owner.get("re8ch.tenant") == spec["tenantRef"]
        if sandbox is not None and not owned(sandbox):
            raise PermissionError("CubeSandbox instance ownership does not match")
        if prior_id and sandbox is None:
            raise RuntimeError("Retained CubeSandbox checkpoint is not observable")
        if sandbox is None:
            matches = [item for item in candidates if owned(item)]
            if len(matches) > 1:
                raise RuntimeError("CubeSandbox instance ownership is ambiguous")
            sandbox = next(iter(matches), None)
        if sandbox is None:
            parameters = spec["parameters"]
            payload = {
                "templateID": CUBE_TEMPLATE_ID, "timeout": parameters["ttlSeconds"],
                "allow_internet_access": parameters["networkClass"] != "restricted",
                "lifecycle": {"onTimeout": "pause" if parameters["retentionClass"] == "checkpoint" else "kill", "autoResume": False},
                "metadata": {"re8ch.tenant": spec["tenantRef"], "re8ch.instance_uid": meta["uid"], "re8ch.instance_name": meta["name"]},
            }
            if parameters["networkClass"] == "internet":
                # CubeVS denies private IPs by default, including the guest resolver.
                dns = socket.gethostbyname("advanced-fabric-dns.kube-system.svc.cluster.local.")
                payload["network"] = {"allowOut": [dns + "/32"]}
            sandbox = self.request("POST", "/sandboxes", payload)
        if not isinstance(sandbox, dict) or not sandbox.get("sandboxID"):
            raise RuntimeError("CubeAPI did not return a sandbox ID")
        sandbox_id = str(sandbox["sandboxID"])
        detail = self.request("GET", "/sandboxes/" + urllib.parse.quote(sandbox_id, safe=""))
        if not isinstance(detail, dict) or detail.get("sandboxID") != sandbox_id:
            raise RuntimeError("CubeSandbox creation could not be read back")
        if str(detail.get("state", "")).lower() == "paused":
            key = (meta.get("annotations") or {}).get("tenancy.re8ch.com/last-operation-key", "")
            attempted = (instance.get("status") or {}).get("resumeAttemptKey")
            if (spec.get("lifecycle") != "Requested" or not isinstance(key, str)
                    or not 8 <= len(key) <= 128 or key == attempted or before_resume is None):
                raise RuntimeError("CubeSandbox checkpoint requires a fresh resume request")
            # Persist admission before the external side effect. A lost response
            # can be observed as running, but must never repeat a consumed intent.
            before_resume(key)
            self.request("POST", "/sandboxes/" + urllib.parse.quote(sandbox_id, safe="") + "/resume", {"timeout": spec["parameters"]["ttlSeconds"]})
            detail = self.request("GET", "/sandboxes/" + urllib.parse.quote(sandbox_id, safe=""))
            if not isinstance(detail, dict) or detail.get("sandboxID") != sandbox_id:
                raise RuntimeError("CubeSandbox resume could not be read back")
        if str(detail.get("state", "")).lower() not in {"running", "ready"}:
            raise RuntimeError("CubeSandbox is not running")
        return detail

    def pause(self, sandbox_id: str) -> None:
        if self.request("POST", f"/sandboxes/{urllib.parse.quote(sandbox_id, safe='')}/pause", {}) is None:
            raise RuntimeError("CubeSandbox no longer exists")

    def delete(self, sandbox_id: str) -> None:
        self.request("DELETE", f"/sandboxes/{urllib.parse.quote(sandbox_id, safe='')}")


def cubesandbox_client(kube) -> CubeSandboxAdmin:
    return CubeSandboxAdmin(CUBE_API_URL, secret_value(kube, "cube-trial", "cube-recovery-secret", "cube-admin-token"))


class LiteLLMAdmin:
    """Small bounded client for LiteLLM's native team and virtual-key APIs."""

    def __init__(self, base_url: str, master_key: str, opener=urllib.request.urlopen):
        if not master_key:
            raise RuntimeError("LiteLLM master credential is unavailable")
        self.base_url = base_url.rstrip("/")
        self.master_key = master_key
        self.opener = opener

    def request(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base_url + path, data=json.dumps(payload, separators=(",", ":")).encode(), method="POST",
            headers={"Authorization": "Bearer " + self.master_key, "Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with self.opener(request, timeout=20) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"LiteLLM API returned HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError("LiteLLM API is unreachable") from exc
        value = json.loads(raw) if raw else {}
        if not isinstance(value, dict):
            raise RuntimeError("LiteLLM API returned an invalid response")
        return value

    def get(self, path: str, query: dict[str, str]) -> dict[str, Any] | None:
        request = urllib.request.Request(
            self.base_url + path + "?" + urllib.parse.urlencode(query), method="GET",
            headers={"Authorization": "Bearer " + self.master_key, "Accept": "application/json"},
        )
        try:
            with self.opener(request, timeout=20) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise RuntimeError(f"LiteLLM API returned HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError("LiteLLM API is unreachable") from exc
        value = json.loads(raw) if raw else {}
        if not isinstance(value, dict):
            raise RuntimeError("LiteLLM API returned an invalid response")
        return value

    def verify_key_models(self, key: str, models: list[str]) -> None:
        scoped = LiteLLMAdmin(self.base_url, key, self.opener)
        inventory = scoped.get("/v1/models", {}) or {}
        visible = {item.get("id") for item in inventory.get("data", []) if isinstance(item, dict)}
        if not set(models).issubset(visible):
            raise PermissionError("Model grant is not effective for this virtual key")

    def ensure_team(self, team_id: str, tenant: str, models: list[str], tpm_limit: int) -> None:
        inventory = self.get("/v1/models", {}) or {}
        published = {item.get("id") for item in inventory.get("data", []) if isinstance(item, dict)}
        if not set(models).issubset(published):
            raise PermissionError("Requested model is not published by LiteLLM")
        info = self.get("/team/info", {"team_id": team_id})
        if info is None:
            # Preserve bootstrap for legacy plans. Never self-grant additional models.
            if not set(models).issubset({"deepseek-v4-flash", "kimi-k2-5"}):
                raise PermissionError("An existing LiteLLM team grant is required")
            self.request("/team/new", {"team_id": team_id, "team_alias": "RE8CH " + tenant,
                                        "models": models, "tpm_limit": tpm_limit,
                                        "metadata": {"tenant_ref": tenant, "managed_by": "re8ch-tenant-provider"}})
            return
        team = info.get("team_info") or {}
        metadata = team.get("metadata") or {}
        granted = team.get("models")
        if (team.get("team_id") != team_id or metadata.get("tenant_ref") != tenant
                or metadata.get("managed_by") != "re8ch-tenant-provider" or team.get("blocked")
                or not isinstance(granted, list) or not set(models).issubset(granted)):
            raise PermissionError("Requested models require an active tenant team grant")
        # Reconciliation of one instance must not rewrite shared team grants or limits.

    def generate_key(self, team_id: str, tenant: str, models: list[str], token_budget: int,
                     concurrency: int, expires_at: str) -> str:
        expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        seconds = max(1, int((expiry - datetime.now(timezone.utc)).total_seconds()))
        value = self.request("/key/generate", {
            "team_id": team_id, "key_alias": "re8ch-" + tenant, "models": models,
            "tpm_limit": token_budget, "max_parallel_requests": concurrency,
            "duration": str(seconds) + "s",
            "metadata": {"tenant_ref": tenant, "managed_by": "re8ch-tenant-provider"},
        })
        key = value.get("key")
        if not isinstance(key, str) or not key.startswith("sk-") or len(key) < 16:
            raise RuntimeError("LiteLLM did not return a usable virtual key")
        return key

    def block_key(self, key: str) -> None:
        self.request("/key/block", {"key": key})


def litellm_client(kube) -> LiteLLMAdmin:
    return LiteLLMAdmin(os.getenv("LITELLM_BASE_URL", "http://litellm.llm-gateway.svc.cluster.local:4000"),
                        secret_value(kube, "llm-gateway", "litellm-runtime", "LITELLM_MASTER_KEY"))


class StalwartAdmin:
    def __init__(self, username: str, password: str, cli: str = "/cli/usr/local/bin/stalwart-cli",
                 opener=urllib.request.urlopen):
        if not username or not password:
            raise RuntimeError("Stalwart recovery credential is unavailable")
        self.cli = cli
        self.opener = opener
        self.base_url = STALWART_PUBLIC_URL.rstrip("/")
        self.api_url = ""
        self.authorization = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        self.env = {**os.environ, "STALWART_USER": username, "STALWART_PASSWORD": password,
                    "STALWART_URL": os.getenv("STALWART_URL", "https://stalwart-admin.service.re8ch.com"),
                    # The reconciler has a read-only root filesystem. Keep the CLI's
                    # transient config and cache in the pod's memory-backed /dev/shm.
                    "HOME": "/dev/shm", "XDG_CONFIG_HOME": "/dev/shm", "XDG_CACHE_HOME": "/dev/shm"}

    def failure_detail(self, stdout: str, stderr: str) -> str:
        parts = []

        def collect(value: Any) -> None:
            if isinstance(value, dict):
                for key in ("type", "code", "status", "error", "message", "description", "details"):
                    item = value.get(key)
                    if isinstance(item, (str, int)):
                        parts.append(f"{key}={item}")
                    elif isinstance(item, (dict, list)):
                        collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)

        for line in (stdout + "\n" + stderr).splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                parts.append(line)
                continue
            if isinstance(value, (dict, list)):
                collect(value)
            elif isinstance(value, str):
                parts.append(value)
        detail = " | ".join(parts)
        for secret in (self.env["STALWART_USER"], self.env["STALWART_PASSWORD"]):
            if secret:
                detail = detail.replace(secret, "<redacted>")
        detail = re.sub(r"(?i)\b(basic|bearer)\s+[A-Za-z0-9._~+/=-]+", r"\1 <redacted>", detail)
        detail = re.sub(r"(?i)\b(password|passwd|secret|token|authorization)\s*[:=]\s*[^\s|,;]+",
                        r"\1=<redacted>", detail)
        detail = re.sub(r"\b[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\b", "<redacted-email>", detail)
        detail = re.sub(r"(?i)(https?://)[^/@\s]+:[^/@\s]+@", r"\1<redacted>@", detail)
        detail = re.sub(r"\s+", " ", detail).strip()
        return detail[:512]

    def run(self, *args: str, stdin: str | None = None) -> str:
        result = subprocess.run([self.cli, *args], input=stdin, text=True, capture_output=True,
                                env=self.env, timeout=90, check=False)
        if result.returncode:
            operation = args[0] if args else "operation"
            detail = self.failure_detail(result.stdout, result.stderr)
            suffix = f": {detail}" if detail else ""
            raise RuntimeError(f"Stalwart CLI {operation} failed (exit {result.returncode}){suffix}")
        return result.stdout

    @staticmethod
    def _provider_error(result: dict[str, Any]) -> str:
        error_type = str(result.get("type") or "provider-error")
        return error_type if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", error_type) else "provider-error"

    def discover_jmap_api(self) -> str:
        if self.api_url:
            return self.api_url
        request = urllib.request.Request(
            self.base_url + "/.well-known/jmap", method="GET",
            headers={"Authorization": self.authorization, "Accept": "application/json"},
        )
        try:
            with self.opener(request, timeout=30) as response:
                session = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Stalwart JMAP session returned HTTP {exc.code}") from None
        except (urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("Stalwart JMAP session discovery failed") from exc
        api_url = str(session.get("apiUrl") or "") if isinstance(session, dict) else ""
        api = urllib.parse.urlparse(api_url)
        origin = urllib.parse.urlparse(self.base_url)
        if (api.scheme, api.hostname, api.port) != (origin.scheme, origin.hostname, origin.port):
            raise RuntimeError("Stalwart JMAP session returned a foreign API origin")
        if (api.scheme != "https" or api.username or api.password or api.path != "/jmap/"
                or api.params or api.query or api.fragment):
            raise RuntimeError("Stalwart JMAP session returned an invalid API URL")
        self.api_url = api_url
        return api_url

    def jmap(self, method: str, arguments: dict[str, Any]) -> dict[str, Any]:
        payload = {"using": ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"],
                   "methodCalls": [[method, arguments, "re8ch"]]}
        request = urllib.request.Request(
            self.discover_jmap_api(), data=json.dumps(payload, separators=(",", ":")).encode(), method="POST",
            headers={"Authorization": self.authorization, "Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with self.opener(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Stalwart JMAP returned HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError("Stalwart JMAP is unreachable") from exc
        try:
            value = json.loads(raw)
            responses = value["methodResponses"]
            returned_method, result, call_id = responses[0]
        except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
            raise RuntimeError("Stalwart JMAP returned an invalid response") from None
        if len(responses) != 1 or call_id != "re8ch" or not isinstance(result, dict):
            raise RuntimeError("Stalwart JMAP returned an unexpected response")
        if returned_method == "error":
            raise RuntimeError(f"Stalwart JMAP {method} failed ({self._provider_error(result)})")
        if returned_method != method:
            raise RuntimeError("Stalwart JMAP returned an unexpected response")
        return result

    def create_app_password(self, account_id: str, description: str, expires_at: str,
                            permissions: dict[str, bool] | None = None) -> tuple[str, str]:
        result = self.jmap("x:AppPassword/set", {"accountId": account_id, "create": {"workload": {
            "description": description, "expiresAt": expires_at, "allowedIps": {},
            "permissions": {"@type": "Replace", "permissions": permissions or STALWART_APP_PASSWORD_PERMISSIONS},
        }}})
        not_created = (result.get("notCreated") or {}).get("workload")
        if isinstance(not_created, dict):
            raise RuntimeError(f"Stalwart application password creation failed ({self._provider_error(not_created)})")
        created = (result.get("created") or {}).get("workload") or {}
        credential_id, secret = str(created.get("id") or ""), str(created.get("secret") or "")
        if not credential_id or not secret.startswith("app_"):
            if credential_id:
                try:
                    self.destroy_app_password(account_id, credential_id)
                except RuntimeError:
                    raise RuntimeError("Stalwart application password creation could not be safely compensated") from None
            raise RuntimeError("Stalwart did not return a native application password")
        return credential_id, secret

    def app_password(self, account_id: str, credential_id: str) -> dict[str, Any] | None:
        result = self.jmap("x:AppPassword/get", {"accountId": account_id, "ids": [credential_id]})
        values = result.get("list") or []
        not_found = result.get("notFound") or []
        if credential_id in not_found and not values:
            return None
        if len(values) != 1 or values[0].get("id") != credential_id:
            raise RuntimeError("Stalwart application password read-back is ambiguous")
        return values[0]

    def app_passwords(self, account_id: str) -> list[dict[str, Any]]:
        result = self.jmap("x:AppPassword/query", {"accountId": account_id, "calculateTotal": True, "limit": 100})
        ids = result.get("ids") or []
        if not isinstance(ids, list) or result.get("total") != len(ids):
            raise RuntimeError("Stalwart application password inventory is incomplete")
        if not ids:
            return []
        fetched = self.jmap("x:AppPassword/get", {"accountId": account_id, "ids": ids})
        values = fetched.get("list") or []
        if len(values) != len(ids) or {item.get("id") for item in values} != set(ids):
            raise RuntimeError("Stalwart application password inventory is ambiguous")
        return values

    def destroy_app_password(self, account_id: str, credential_id: str) -> None:
        result = self.jmap("x:AppPassword/set", {"accountId": account_id, "destroy": [credential_id]})
        if credential_id not in (result.get("destroyed") or []):
            not_destroyed = result.get("notDestroyed") or {}
            if not_destroyed.get(credential_id, {}).get("type") == "notFound":
                return
            error = not_destroyed.get(credential_id) if isinstance(not_destroyed.get(credential_id), dict) else {}
            raise RuntimeError(f"Stalwart application password revocation failed ({self._provider_error(error)})")

    def rows(self, object_type: str, fields: str) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.run("query", object_type, "--fields", fields, "--json").splitlines() if line.strip()]

    def ensure_oidc_user(self, email: str, description: str, quota_bytes: int) -> str:
        local, _, domain_name = email.partition("@")
        domains = self.rows("Domain", "id,name")
        domain = next((item for item in domains if item.get("name") == domain_name), None)
        if not domain:
            raise PermissionError("verified organization email domain is not platform-managed by Stalwart")
        matches = [item for item in self.rows("Account", "id,name,domainId,roles")
                   if item.get("name") == local and item.get("domainId") == domain["id"]]
        if len(matches) > 1:
            raise PermissionError("Stalwart account identity is ambiguous")
        account = {"@type": "upsert", "object": "Account", "matchOn": ["name", "domainId"],
                   "value": {"tenant-user": {"@type": "User", "name": local, "domainId": domain["id"],
                   "description": description, "roles": {"@type": "User"}, "permissions": {"@type": "Inherit"},
                   "aliases": {}, "encryptionAtRest": {"@type": "Disabled"}}}}
        quota = {"@type": "update", "object": "Account", "id": "#tenant-user",
                 "value": {"quotas/maxDiskQuota": quota_bytes}}
        plan = "\n".join(json.dumps(operation) for operation in (account, quota)) + "\n"
        self.run("apply", "--stdin", "--json", stdin=plan)
        matches = [item for item in self.rows("Account", "id,name,domainId,roles")
                   if item.get("name") == local and item.get("domainId") == domain["id"]]
        if len(matches) != 1 or matches[0].get("roles") != {"@type": "User"}:
            raise RuntimeError("Stalwart account verification failed")
        return str(matches[0]["id"])


def stalwart_client(kube) -> StalwartAdmin:
    raw = secret_value(kube, "mail-system", "stalwart-recovery-admin", "STALWART_RECOVERY_ADMIN")
    username, separator, password = raw.partition(":")
    if separator != ":":
        raise RuntimeError("Stalwart recovery credential is invalid")
    return StalwartAdmin(username, password)


def stalwart_credential_name(instance: dict[str, Any]) -> tuple[str, str]:
    tenant = instance["spec"]["tenantRef"]
    credential_id = uuid.uuid5(uuid.NAMESPACE_URL, f"stalwart:{tenant}:{instance['metadata']['uid']}:app-password").hex
    return "stalwart-app-" + credential_id, credential_id


def stalwart_credential_description(instance: dict[str, Any]) -> str:
    return "RE8CH workload " + hashlib.sha256(instance["metadata"]["uid"].encode()).hexdigest()[:16]


def stalwart_credential_labels(instance: dict[str, Any]) -> dict[str, str]:
    tenant = instance["spec"]["tenantRef"]
    subject = instance["spec"]["parameters"]["identityUserRef"]
    return {"credentials.re8ch.com/provider": "stalwart", "credentials.re8ch.com/tenant": tenant,
            "credentials.re8ch.com/subject": hashlib.sha256(subject.encode()).hexdigest()[:32],
            "credentials.re8ch.com/type": "app-password-source"}


def stalwart_credential_data(secret: dict[str, Any], instance: dict[str, Any],
                             account_id: str = "", email: str = "") -> dict[str, str]:
    labels = secret.get("metadata", {}).get("labels") or {}
    expected_labels = stalwart_credential_labels(instance)
    if any(labels.get(key) != value for key, value in expected_labels.items()):
        raise PermissionError("managed Stalwart credential ownership does not match")
    try:
        data = {key: base64.b64decode(value, validate=True).decode()
                for key, value in (secret.get("data") or {}).items()}
    except (binascii.Error, ValueError, UnicodeError) as exc:
        raise PermissionError("managed Stalwart credential data is invalid") from exc
    tenant = instance["spec"]["tenantRef"]
    subject = instance["spec"]["parameters"]["identityUserRef"]
    if (data.get("tenant") != tenant or data.get("subject") != subject
            or data.get("origin") != STALWART_PUBLIC_URL
            or data.get("credentialType") != "stalwart-app-password-v1"
            or not data.get("accountID") or not data.get("providerCredentialID")
            or not data.get("password", "").startswith("app_")
            or account_id and data.get("accountID") != account_id
            or email and data.get("username") != email):
        raise PermissionError("managed Stalwart credential binding does not match")
    return data


# Provider permissions use Stalwart's native object verbs. Calendar/set
# subscription changes are updates. No calendar create/delete or contact delete.
STALWART_DIRECTORY_RIGHTS = {
    "contacts.read": ("jmapAddressBookGet", "jmapContactCardGet", "jmapContactCardQuery"),
    "contacts.write": ("jmapContactCardCreate", "jmapContactCardUpdate"),
    "calendar.read": ("jmapCalendarGet",),
    "calendar.subscribe": ("jmapCalendarUpdate",),
}


def stalwart_directory_grant(instance, data, now):
    """Read only the current provider-owned grant projection, never tenant input."""
    baseline = (STALWART_APP_PASSWORD_PERMISSIONS, None)
    raw = data.get("collaborationGrant")
    if not raw:
        return baseline
    try:
        grant = json.loads(raw)
        tenant = instance["spec"]["tenantRef"]
        subject = instance["spec"]["parameters"]["identityUserRef"]
        _, credential_id = stalwart_credential_name(instance)
        expected = {"state": "Ready", "tenant": tenant, "subject": subject,
                    "workloadSubject": subject, "instanceUID": instance["metadata"]["uid"],
                    "accountID": data["accountID"],
                    "providerCredentialRef": f"credential://stalwart/{tenant}/{credential_id}"}
        if not isinstance(grant, dict) or any(grant.get(k) != v for k, v in expected.items()):
            return baseline
        expires = datetime.fromisoformat(grant["expiresAt"].replace("Z", "+00:00"))
        scopes = grant["scopes"]
        if (expires.tzinfo is None or expires <= now + timedelta(minutes=1)
                or not isinstance(scopes, list) or len(set(scopes)) != len(scopes)
                or not set(scopes) <= set(STALWART_DIRECTORY_RIGHTS) | {"mail.read", "mail.send"}
                or "contacts.write" in scopes and "contacts.read" not in scopes
                or "calendar.subscribe" in scopes and "calendar.read" not in scopes):
            return baseline
        extra = {name: True for scope in scopes for name in STALWART_DIRECTORY_RIGHTS.get(scope, ())}
        if extra:
            return STALWART_APP_PASSWORD_PERMISSIONS | extra, expires.astimezone(timezone.utc)
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        pass
    return baseline


def reconcile_stalwart_credential(kube, instance: dict[str, Any], client: StalwartAdmin,
                                  email: str, account_id: str) -> str:
    tenant = instance["spec"]["tenantRef"]
    subject = instance["spec"]["parameters"]["identityUserRef"]
    name, credential_ref = stalwart_credential_name(instance)
    description = stalwart_credential_description(instance)
    labels = stalwart_credential_labels(instance)
    existing = None
    try:
        existing = kube.get("secrets", name, "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    prior_id = ""
    now = datetime.now(timezone.utc)
    permissions, grant_end = STALWART_APP_PASSWORD_PERMISSIONS, None
    if existing is None:
        # A pod can stop after the provider creates the one-time secret but
        # before Kubernetes persists it. The deterministic description makes
        # those untracked credentials recoverable without exposing their value.
        for native in client.app_passwords(account_id):
            if native.get("description") == description:
                client.destroy_app_password(account_id, str(native.get("id") or ""))
    if existing is not None:
        data = stalwart_credential_data(existing, instance, account_id, email)
        predecessor_id = data.get("predecessorCredentialID", "")
        if predecessor_id:
            client.destroy_app_password(account_id, predecessor_id)
            kube.patch("secrets", name, {"metadata": {"labels": labels},
                       "stringData": {"predecessorCredentialID": ""}}, "credential-broker", "api/v1")
        prior_id = data.get("providerCredentialID", "")
        try:
            expires_at = datetime.fromisoformat(data.get("expiresAt", "").replace("Z", "+00:00"))
        except ValueError as exc:
            raise PermissionError("managed Stalwart credential expiry is invalid") from exc
        native = client.app_password(account_id, prior_id) if prior_id else None
        permissions, grant_end = stalwart_directory_grant(instance, data, now)
        expected_permissions = {"@type": "Replace", "permissions": permissions}
        rotation_due = expires_at <= now + timedelta(days=STALWART_APP_PASSWORD_ROTATE_DAYS)
        if grant_end:
            # A short grant ending at the credential deadline must not cause
            # repeated rotations during the ordinary early renewal window.
            grant_end = grant_end.replace(microsecond=0)
            rotation_due = expires_at > grant_end or (rotation_due and expires_at < grant_end)
        if (native is not None and native.get("description") == description
                and native.get("expiresAt") == data.get("expiresAt")
                and native.get("permissions") == expected_permissions
                and not rotation_due):
            return f"credential://stalwart/{tenant}/{credential_ref}"
    expires = now + timedelta(days=STALWART_APP_PASSWORD_TTL_DAYS)
    if grant_end:
        expires = min(expires, grant_end)
    expires_at = expires.isoformat(timespec="seconds").replace("+00:00", "Z")
    provider_id, password = client.create_app_password(account_id, description, expires_at, permissions)
    value = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": "credential-broker",
             "labels": labels}, "type": "Opaque", "stringData": {
                 "tenant": tenant, "subject": subject, "origin": STALWART_PUBLIC_URL, "accountID": account_id,
                 "username": email, "password": password, "credentialType": "stalwart-app-password-v1",
                 "providerCredentialID": provider_id, "predecessorCredentialID": prior_id, "expiresAt": expires_at,
             }}
    try:
        if existing is None:
            kube.create("secrets", value, "credential-broker", "api/v1")
        else:
            # A concurrent custody revocation must win over this rotation.
            if existing["metadata"].get("resourceVersion"):
                value["metadata"]["resourceVersion"] = existing["metadata"]["resourceVersion"]
            kube.patch("secrets", name, value, "credential-broker", "api/v1")
    except Exception:
        client.destroy_app_password(account_id, provider_id)
        raise
    if prior_id:
        client.destroy_app_password(account_id, prior_id)
        kube.patch("secrets", name, {"metadata": {"labels": labels},
                   "stringData": {"predecessorCredentialID": ""}}, "credential-broker", "api/v1")
    return f"credential://stalwart/{tenant}/{credential_ref}"


def revoke_stalwart_credential(kube, instance: dict[str, Any], client: StalwartAdmin) -> None:
    name, _ = stalwart_credential_name(instance)
    try:
        secret = kube.get("secrets", name, "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            provider_ref = ((instance.get("status") or {}).get("access") or {}).get("providerAccountRef", "")
            prefix = "stalwart-account://"
            if not provider_ref.startswith(prefix) or len(provider_ref) == len(prefix):
                return
            account_id = provider_ref[len(prefix):]
            description = stalwart_credential_description(instance)
            for native in client.app_passwords(account_id):
                if native.get("description") == description and native.get("id"):
                    client.destroy_app_password(account_id, str(native["id"]))
            return
        raise
    data = stalwart_credential_data(secret, instance)
    provider_ref = ((instance.get("status") or {}).get("access") or {}).get("providerAccountRef", "")
    if provider_ref and provider_ref != "stalwart-account://" + data["accountID"]:
        raise PermissionError("managed Stalwart credential binding does not match")
    client.destroy_app_password(data["accountID"], data["providerCredentialID"])
    if data.get("predecessorCredentialID"):
        client.destroy_app_password(data["accountID"], data["predecessorCredentialID"])
    kube.delete("secrets", name, "credential-broker", "api/v1")


def reconcile_stalwart(kube, instance: dict[str, Any], client: StalwartAdmin, identity: IdentityStore) -> dict[str, Any]:
    tenant = instance["spec"]["tenantRef"]
    parameters = instance["spec"]["parameters"]
    email = identity.human_email(tenant, parameters["identityUserRef"])
    account_id = client.ensure_oidc_user(email, "RE8CH " + tenant + " organization member", parameters["storageGiB"] * 1024 ** 3)
    credential_ref = reconcile_stalwart_credential(kube, instance, client, email, account_id)
    digest = hashlib.sha256((tenant + "\n" + account_id).encode()).hexdigest()[:32]
    return {"accessRef": f"account://stalwart/{tenant}/{digest}", "providerAccountRef": "stalwart-account://" + account_id,
            "email": email, "storageGiB": parameters["storageGiB"], "retentionClass": parameters["retentionClass"],
            "authorizationState": "WorkloadBindingRequired", "providerCredentialRef": credential_ref,
            "credentialMaterialReturned": False}


def reconcile_litellm(kube, instance: dict[str, Any], client: LiteLLMAdmin) -> dict[str, Any]:
    tenant = instance["spec"]["tenantRef"]
    parameters = instance["spec"]["parameters"]
    credential_id = uuid.uuid5(uuid.NAMESPACE_URL, f"litellm:{tenant}:{instance['metadata']['uid']}:virtual-key").hex
    name = "litellm-" + credential_id
    reference = f"credential://litellm/{tenant}/{credential_id}"
    team_id = "re8ch-" + tenant
    client.ensure_team(team_id, tenant, parameters["models"], parameters["tokenBudget"])
    try:
        secret = kube.get("secrets", name, "credential-broker", "api/v1")
        labels = secret.get("metadata", {}).get("labels", {})
        if labels.get("credentials.re8ch.com/tenant") != tenant or labels.get("credentials.re8ch.com/provider") != "litellm":
            raise PermissionError("managed LiteLLM credential ownership does not match")
        data = secret.get("data") or {}
        if base64.b64decode(data["team_id"], validate=True).decode() != team_id:
            raise PermissionError("managed LiteLLM credential team does not match")
        key = base64.b64decode(data["key"], validate=True).decode()
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        key = client.generate_key(team_id, tenant, parameters["models"], parameters["tokenBudget"],
                                  parameters["concurrency"], parameters["expiresAt"])
        value = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": "credential-broker",
                 "labels": {"credentials.re8ch.com/provider": "litellm", "credentials.re8ch.com/tenant": tenant,
                            "credentials.re8ch.com/type": "virtual-key"}}, "type": "Opaque",
                 "stringData": {"key": key, "team_id": team_id}}
        try:
            kube.create("secrets", value, "credential-broker", "api/v1")
        except urllib.error.HTTPError as create_exc:
            # Never leave an untracked native key active after a racing create.
            client.block_key(key)
            if create_exc.code != 409:
                raise
            return reconcile_litellm(kube, instance, client)
    client.verify_key_models(key, parameters["models"])
    return {"accessRef": reference, "teamRef": "team://litellm/" + team_id,
            "models": parameters["models"], "tokenBudget": parameters["tokenBudget"],
            "concurrency": parameters["concurrency"], "expiresAt": parameters["expiresAt"],
            "credentialMaterialReturned": False}


def revoke_litellm(kube, instance: dict[str, Any], client: LiteLLMAdmin) -> None:
    access = ((instance.get("status") or {}).get("access") or {}).get("accessRef", "")
    match = re.fullmatch(r"credential://litellm/([a-z0-9][-a-z0-9]*)/([a-f0-9]{32})", access)
    if not match or match.group(1) != instance["spec"]["tenantRef"]:
        return
    secret = kube.get("secrets", "litellm-" + match.group(2), "credential-broker", "api/v1")
    key = base64.b64decode((secret.get("data") or {})["key"]).decode()
    client.block_key(key)
    # Removal is deliberately ordered after native revocation. A later resume
    # must mint a fresh virtual key instead of reusing the blocked material.
    kube.delete("secrets", "litellm-" + match.group(2), "credential-broker", "api/v1")


def managed_credential(kube, instance: dict[str, Any], provider: str, project: str, username: str, *, create_if_missing: bool = True) -> tuple[str | None, str | None]:
    """Create material before the external user, so retries recover after a crash."""
    tenant = instance["spec"]["tenantRef"]
    credential_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{provider}:{tenant}:{instance['metadata']['uid']}:human").hex
    name = f"{provider}-{credential_id}"
    reference = f"credential://{provider}/{tenant}/{credential_id}"
    try:
        existing = kube.get("secrets", name, "credential-broker", "api/v1")
        labels = existing.get("metadata", {}).get("labels", {})
        if labels.get("credentials.re8ch.com/tenant") != tenant or labels.get("credentials.re8ch.com/provider") != provider:
            raise PermissionError("managed credential ownership does not match")
        return reference, base64.b64decode(existing["data"]["password"]).decode()
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    if not create_if_missing:
        return None, None
    password = secrets.token_urlsafe(32)
    value = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": "credential-broker", "labels": {"credentials.re8ch.com/provider": provider, "credentials.re8ch.com/tenant": tenant, "credentials.re8ch.com/project": project, "credentials.re8ch.com/type": "human"}}, "type": "Opaque", "stringData": {"username": username, "password": password, "project": project}}
    try:
        kube.create("secrets", value, "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise
        return managed_credential(kube, instance, provider, project, username, create_if_missing=create_if_missing)
    return reference, password


def oauth_web_identity(identity_user_ref: str, email: str) -> dict[str, Any]:
    """Publish identity intent without copying a token, session, or client secret."""
    try:
        identity_user_ref = str(uuid.UUID(identity_user_ref))
    except ValueError as exc:
        raise PermissionError("pg-identity user reference is invalid") from exc
    return {
        "authentication": "oauth",
        "issuer": IDENTITY_OAUTH_ISSUER,
        "subjectRef": f"identity://pg-identity/{identity_user_ref}",
        "email": email,
        "state": "Declared",
        "runtimeVerified": False,
    }


class GrafanaHTTPError(RuntimeError):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"Grafana API returned HTTP {status}")


class GrafanaAdmin:
    def __init__(self, base_url: str, username: str, password: str, opener=urllib.request.urlopen):
        self.base_url = base_url.rstrip("/")
        self.authorization = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        self.opener = opener

    def request(self, method: str, path: str, payload: Any = None, org_id: int | None = None, *, missing_ok: bool = False) -> Any:
        data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        headers = {"Authorization": self.authorization, "Accept": "application/json", "Content-Type": "application/json"}
        if org_id is not None:
            headers["X-Grafana-Org-Id"] = str(org_id)
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with self.opener(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and missing_ok:
                return None
            raise GrafanaHTTPError(exc.code) from None
        except urllib.error.URLError as exc:
            raise RuntimeError("Grafana API is unreachable") from exc
        return json.loads(raw) if raw else {}

    def user(self, login: str) -> dict[str, Any] | None:
        return self.request("GET", "/api/users/lookup?loginOrEmail=" + urllib.parse.quote(login, safe=""), missing_ok=True)

    def reset_user_password(self, user_id: int, password: str) -> None:
        self.request("PUT", f"/api/admin/users/{user_id}/password", {"password": password})

    def ensure_human(self, org_id: int, login: str, email: str, role: str, password: str | None) -> int:
        user = self.user(login)
        if user is None:
            if not password:
                raise RuntimeError("Grafana human account password is unavailable")
            self.request("POST", "/api/admin/users", {"name": login, "email": email, "login": login, "password": password})
            user = self.user(login)
        if not user or str(user.get("email", "")).lower() != email.lower():
            raise PermissionError("Grafana human account identity does not match")
        user_id = int(user["id"])
        members = self.request("GET", f"/api/orgs/{org_id}/users")
        member = next((item for item in members if int(item.get("userId") or item.get("userID") or 0) == user_id), None)
        if member is None:
            self.request("POST", f"/api/orgs/{org_id}/users", {"loginOrEmail": login, "role": role})
        elif member.get("role") != role:
            self.request("PATCH", f"/api/orgs/{org_id}/users/{user_id}", {"role": role})
        if org_id != 1:
            main_members = self.request("GET", "/api/orgs/1/users")
            if any(int(item.get("userId") or item.get("userID") or 0) == user_id for item in main_members):
                self.request("DELETE", f"/api/orgs/1/users/{user_id}")
        return user_id


def harbor_client(kube) -> HarborClient:
    return HarborClient(
        HARBOR_URL,
        "admin",
        secret_value(kube, "harbor", "harbor-core-env", "HARBOR_ADMIN_PASSWORD"),
    )


def grafana_client(kube) -> GrafanaAdmin:
    return GrafanaAdmin(GRAFANA_ADMIN_URL, secret_value(kube, "observability-system", "re8ch-grafana-admin", "user"), secret_value(kube, "observability-system", "re8ch-grafana-admin", "password"))


def auto_grafana_name(tenant: str, namespace: str) -> str:
    return f"Tenant {tenant} {namespace}"


def auto_metrics_id(tenant: str, namespace: str, kind: str) -> str:
    digest = hashlib.sha256(f"{tenant}:{namespace}".encode()).hexdigest()[:20]
    uid = f"tenant-{digest}-{kind}"
    if len(uid) > 40:
        raise ValueError("Grafana datasource UID exceeds the 40-character limit")
    return uid


def auto_org(client: GrafanaAdmin, tenant: str, namespace: str, *, create: bool) -> dict[str, Any] | None:
    name = auto_grafana_name(tenant, namespace)
    path = "/api/orgs/name/" + urllib.parse.quote(name, safe="")
    org = client.request("GET", path, missing_ok=True)
    if org is None and create:
        client.request("POST", "/api/orgs", {"name": name})
        org = client.request("GET", path)
    if org and (org.get("name") != name or int(org.get("id") or 0) <= 1):
        raise PermissionError("Grafana organization identity is unsafe")
    return org


def database_bindings(kube, tenant: str) -> list[str]:
    """Accept only operator-pinned credentials in a namespace owned by this tenant."""
    entries = json.loads(os.getenv("GRAFANA_DATABASE_BINDINGS_JSON", "[]"))
    if not isinstance(entries, list):
        raise PermissionError("database metrics bindings must be a list")
    seen = set()
    databases = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"tenantRef", "database", "namespace", "secretName", "secretUID"}:
            raise PermissionError("database metrics binding has invalid fields")
        db, owner, ns, name, uid = (entry[key] for key in ("database", "tenantRef", "namespace", "secretName", "secretUID"))
        if (not all(isinstance(value, str) for value in (db, owner, ns, name, uid))
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", db)
                or not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", ns)
                or not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", name)
                or not re.fullmatch(r"[0-9a-f-]{36}", uid) or db in seen):
            raise PermissionError("database metrics binding is ambiguous or invalid")
        seen.add(db)
        if owner != tenant:
            continue
        namespace = kube.get("namespaces", ns, api="api/v1")
        if (namespace.get("metadata", {}).get("labels") or {}).get("tenancy.re8ch.com/tenant") != tenant:
            raise PermissionError("database credential namespace is outside the tenant")
        credential = kube.get("secrets", name, ns, "api/v1")
        meta = credential.get("metadata") or {}
        if (meta.get("uid") != uid or (meta.get("labels") or {}).get("re8ch.com/database") != db
                or (meta.get("labels") or {}).get("re8ch.com/secret-purpose") != "postgres-credentials"
                or base64.b64decode((credential.get("data") or {}).get("PGDATABASE", "")).decode() != db):
            raise PermissionError("database credential ownership or identity has changed")
        databases.append(db)
    return sorted(databases)


def auto_vmuser(kube, tenant: str, namespace: str, kind: str, database: str | None = None) -> tuple[str, str]:
    name = auto_metrics_id(tenant, namespace, kind)
    if database:
        filters = [("datname", database), ("job", "pigsty-pg-re8ch-exporters")]
    elif kind == "app":
        filters = [("namespace", namespace)]
    elif kind == "kube":
        filters = [("exported_namespace", namespace), ("job", "re8ch-kube-state-metrics")]
    else:
        raise PermissionError("unsupported metrics scope")
    url = METRICS_VMSELECT_URL + "?" + urllib.parse.urlencode([("extra_label", f"{key}={value}") for key, value in filters])
    labels = {"observability.re8ch.com/tenant-metrics-user": "true", "tenancy.re8ch.com/tenant": tenant,
              "observability.re8ch.com/runtime-namespace": namespace, "observability.re8ch.com/metric-kind": "db" if database else kind}
    if database:
        labels["observability.re8ch.com/database"] = database
    spec = {"username": name, "generatePassword": True, "targetRefs": [{"static": {"url": url}, "paths": METRICS_PATHS}]}
    value = {"apiVersion": "operator.victoriametrics.com/v1beta1", "kind": "VMUser",
             "metadata": {"name": name, "namespace": "credential-broker", "labels": labels}, "spec": spec}
    try:
        existing = kube.get("vmusers", name, "credential-broker", VMUSER_API)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        try:
            existing = kube.create("vmusers", value, "credential-broker", VMUSER_API)
        except urllib.error.HTTPError as conflict:
            if conflict.code != 409:
                raise
            existing = kube.get("vmusers", name, "credential-broker", VMUSER_API)
    if (existing.get("metadata", {}).get("labels") or {}) != labels or existing.get("spec") != spec:
        raise PermissionError("VMUser tenant scope or ownership differs from the declaration")
    try:
        credential = kube.get("secrets", "vmuser-" + name, "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError("VMUser credential is still being generated") from None
        raise
    owners = credential.get("metadata", {}).get("ownerReferences") or []
    if not any(owner.get("uid") == existing.get("metadata", {}).get("uid") and owner.get("kind") == "VMUser" for owner in owners):
        raise PermissionError("VMUser credential owner does not match")
    data = credential.get("data") or {}
    username = base64.b64decode(data.get("username", "")).decode()
    password = base64.b64decode(data.get("password", "")).decode()
    if username != name or not password:
        raise RuntimeError("VMUser generated credential is invalid")
    return username, password


def ensure_auto_grafana_scope(kube, instance: dict[str, Any], client: GrafanaAdmin) -> tuple[int, dict[str, dict[str, str]]]:
    tenant, namespace = instance["spec"]["tenantRef"], instance["metadata"]["namespace"]
    if control.runtime_namespace(tenant) != namespace:
        raise PermissionError("Grafana metrics namespace is outside the active tenant")
    parameters = instance["spec"]["parameters"]
    if set(parameters["datasourceRefs"]) != {"app", "kube"} or parameters["folderRefs"]:
        raise PermissionError("Grafana auto provisioning requires app and kube metrics without external folders")
    try:
        databases = database_bindings(kube, tenant)
    except Exception:
        revoke_grafana(instance, client, kube=kube)
        raise
    org = auto_org(client, tenant, namespace, create=True)
    org_id = int(org["id"])
    prior_org = ((instance.get("status") or {}).get("access") or {}).get("organizationId")
    if prior_org and int(prior_org) != org_id:
        revoke_grafana(instance, client, kube=kube)
        raise PermissionError("Grafana tenant organization identity has changed")
    sources = [(kind, None) for kind in ("app", "kube")]
    sources += [("db-" + hashlib.sha256(db.encode()).hexdigest()[:8], db) for db in databases]
    expected_uids = {auto_metrics_id(tenant, namespace, kind) for kind, _ in sources}
    existing = client.request("GET", "/api/datasources", org_id=org_id)
    extras = {item.get("uid") for item in existing} - expected_uids
    if extras:
        revoke_grafana(instance, client, kube=kube)
        managed_prefix = auto_metrics_id(tenant, namespace, "db-")
        if any(not isinstance(uid, str) or not uid.startswith(managed_prefix) for uid in extras):
            raise PermissionError("Grafana tenant organization has an undeclared datasource")
        for uid in extras:
            client.request("DELETE", "/api/datasources/uid/" + uid, org_id=org_id)
    bindings = {}
    for kind, database in sources:
        uid = auto_metrics_id(tenant, namespace, kind)
        try:
            username, password = auto_vmuser(kube, tenant, namespace, kind, database)
        except PermissionError:
            revoke_grafana(instance, client, kube=kube)
            raise
        credential_hash = hashlib.sha256(password.encode()).hexdigest()
        desired = {"uid": uid, "name": f"Tenant {tenant} {namespace} {database or kind}", "type": "prometheus", "access": "proxy",
                   "url": METRICS_AUTH_URL, "basicAuth": True, "basicAuthUser": username,
                   "secureJsonData": {"basicAuthPassword": password},
                   "jsonData": {"httpMethod": "POST", "re8chCredentialHash": credential_hash}}
        datasource = client.request("GET", "/api/datasources/uid/" + uid, org_id=org_id, missing_ok=True)
        if datasource is None:
            client.request("POST", "/api/datasources", desired, org_id=org_id)
        elif (datasource.get("orgId") != org_id or datasource.get("uid") != uid
              or datasource.get("type") != "prometheus" or datasource.get("access") != "proxy"
              or datasource.get("url") != METRICS_AUTH_URL or not datasource.get("basicAuth")
              or datasource.get("basicAuthUser") != username):
            revoke_grafana(instance, client, kube=kube)
            raise PermissionError("Grafana datasource tenant boundary has drifted")
        elif (datasource.get("jsonData") or {}).get("re8chCredentialHash") != credential_hash:
            client.request("PUT", f"/api/datasources/uid/{uid}", desired, org_id=org_id)
        bindings[uid] = {"url": METRICS_AUTH_URL, "basicAuthUser": username}
    # A generated VMUser Secret may precede VMAuth's config reload. Check the
    # same Grafana proxy path a browser or HTTP API user will use before Ready.
    for uid in bindings:
        response = client.request("GET", f"/api/datasources/proxy/uid/{uid}/api/v1/query?query=up", org_id=org_id)
        if response.get("status") != "success":
            raise RuntimeError("Grafana tenant datasource is not queryable yet")
    return org_id, bindings


def previously_managed_account(kube, instance: dict[str, Any], login: str) -> bool:
    """Only a terminal instance for this same user authorizes password recovery."""
    spec, meta = instance["spec"], instance["metadata"]
    for previous in kube.list("tenantserviceinstances", meta["namespace"]):
        old_spec, old_meta = previous.get("spec") or {}, previous.get("metadata") or {}
        old_status = previous.get("status") or {}
        access = old_status.get("access") or {}
        if old_meta.get("uid") == meta["uid"]:
            continue
        if (old_spec.get("tenantRef") == spec["tenantRef"]
                and old_spec.get("serviceClass") == spec["serviceClass"]
                and (old_spec.get("parameters") or {}).get("identityUserRef") == spec["parameters"]["identityUserRef"]
                and old_spec.get("lifecycle") == "Deleting" and old_status.get("phase") == "Deleted"
                and access.get("humanLogin") == login and access.get("humanCredentialRef")):
            return True
    return False


def reconcile_harbor(kube, instance: dict[str, Any], client: HarborClient, identity_email: str) -> dict[str, Any]:
    tenant = instance["spec"]["tenantRef"]
    project = instance["spec"]["parameters"]["project"]
    catalog = json.loads(kube.get("configmaps", "harbor-tenant-catalog", "ai-operations", "api/v1")["data"]["harbor-tenants.json"])["tenants"]
    # The Tenant declaration and class grant are the authority for new tenants.
    # Legacy catalog entries only preserve existing native account names.
    desired = desired_tenant(tenant, catalog.get(tenant))
    if desired["project"] != project:
        raise PermissionError("Harbor catalog project differs from TenantDefinition")
    declared_email = ((catalog.get(tenant) or {}).get("harbor") or {}).get("accountEmail")
    if declared_email and declared_email.lower() != identity_email.lower():
        raise PermissionError("Harbor catalog email differs from the bound Supabase user")
    quota = instance["spec"]["parameters"]["quotaGiB"]
    live = client.find_project(project)
    if not live:
        client.create_project(project, quota)
        live = client.find_project(project)
    if not live or (live.get("metadata") or {}).get("public") not in {"false", False}:
        raise RuntimeError("private Harbor project could not be verified")
    client.ensure_project_quota(int(live["project_id"]), quota)
    user = client.find_user(desired["username"])
    reference = instance.get("status", {}).get("humanCredentialRef")
    if not user:
        reference, password = managed_credential(kube, instance, "harbor", project, desired["username"])
        client.create_user(desired["username"], identity_email, password or "")
    elif str(user.get("email") or "").lower() != identity_email.lower():
        raise PermissionError("existing Harbor account email differs from the bound Supabase user")
    elif not reference:
        reference, password = managed_credential(kube, instance, "harbor", project, desired["username"], create_if_missing=False)
        if not reference and previously_managed_account(kube, instance, desired["username"]):
            reference, password = managed_credential(kube, instance, "harbor", project, desired["username"])
            client.reset_user_password(int(user["user_id"]), password or "")
    if not reference:
        raise RuntimeError("existing Harbor human account requires credential adoption")
    role_id = {"pull": 3, "build-push": 2, "project-admin": 1}[instance["spec"]["plan"]]
    client.ensure_project_role(project, desired["username"], role_id)
    for robot_id in instance.get("status", {}).get("suspendedRobotIds") or []:
        robot = client.robot(int(robot_id))
        permissions = robot.get("permissions") or []
        if (robot.get("id") != robot_id or robot.get("level") != "project"
                or len(permissions) != 1 or permissions[0].get("namespace") != project
                or str(robot.get("description") or "").startswith("RE8CH tenant-owned robot for ")):
            raise PermissionError("Harbor restore target changed ownership")
        client.disable_robot(int(robot_id), False)
        if client.robot(int(robot_id)).get("disable") is not False:
            raise RuntimeError("Harbor restore was not observed")
    if not client.find_user(desired["username"]) or not client.find_project(project):
        raise RuntimeError("Harbor project or human account verification failed")
    return {"project": project, "humanLogin": desired["username"], "humanCredentialRef": reference,
            "webIdentity": oauth_web_identity(instance["spec"]["parameters"]["identityUserRef"], identity_email),
            "webUrl": HARBOR_URL, "quotaGiB": quota, "nativeRoleId": role_id, "credentialMaterialReturned": False}


def project_observer(kube, project):
    try:
        binding = kube.get("secrets", f"harbor-{project}-observer-v1", "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    data = binding["data"]
    def field(key):
        return base64.b64decode(data[key], validate=True).decode()
    if field("project") != project:
        raise PermissionError("Harbor observer project mismatch")
    return HarborClient(HARBOR_URL, field("username"), field("password"))


def verify_observed_project(reader, project, quota):
    path = "/projects/" + reader.quote(project)
    live = reader.request("GET", path)
    if live.get("name") != project or (live.get("metadata") or {}).get("public") not in ("false", False):
        raise PermissionError("Harbor observer requires the private tenant project")
    summary = reader.request("GET", path + "/summary")
    if ((summary.get("quota") or {}).get("hard") or {}).get("storage") != quota * 1024**3:
        raise PermissionError("Harbor project quota differs from the tenant plan")


PROMOTION_SLOT = "registry-promotion-binding"
PROMOTION_PATH = "/api/v1/namespaces/tenant-infrastructure/secrets/" + PROMOTION_SLOT
_promotion_attempt = None


def project_verified_compocv(kube, instance, source, reference, robot_id):
    """Use only the dedicated robot already verified by the provider in this reconcile."""
    global _promotion_attempt
    meta, spec = instance["metadata"], instance["spec"]
    window = os.environ.get("COMPOCV_PROMOTION_WINDOW")
    if (not window or _promotion_attempt == window or meta.get("name") != "compocv-processor-promotion"
            or meta.get("namespace") != "compocv-default" or spec.get("tenantRef") != "compocv"):
        return
    pins = json.loads(window)
    if set(pins) != {"instanceUID", "sourceUID", "sourceVersion", "targetUID", "targetVersion", "issuedAt", "expiresAt"}:
        raise PermissionError("fixed promotion window required")
    now = int(time.time())
    if (type(pins["expiresAt"]) is not int or type(pins["issuedAt"]) is not int
            or not 0 < pins["expiresAt"] - pins["issuedAt"] <= 600 or pins["issuedAt"] > now):
        raise PermissionError("invalid promotion window")
    if pins["expiresAt"] <= now:
        return
    for key in ("instanceUID", "sourceUID", "targetUID"):
        if not isinstance(pins[key], str) or str(uuid.UUID(pins[key])) != pins[key]:
            raise PermissionError("invalid promotion object identity")
    for key in ("sourceVersion", "targetVersion"):
        if not isinstance(pins[key], str) or not re.fullmatch(r"[1-9][0-9]*", pins[key]):
            raise PermissionError("invalid promotion version")
    uid = pins["instanceUID"]
    slot_id = uuid.uuid5(uuid.NAMESPACE_URL, f"harbor:compocv:{uid}:tenant-robot").hex
    status = instance.get("status") or {}
    access = status.get("access") or {}
    if (meta.get("uid") != uid or meta.get("deletionTimestamp")
            or meta.get("labels", {}).get("tenancy.re8ch.com/tenant") != "compocv"
            or spec.get("serviceClass") != "registry.harbor.v1" or spec.get("plan") != "build-push"
            or spec.get("lifecycle") != "Requested" or spec["parameters"].get("project") != "compocv"
            or "identityUserRef" in spec["parameters"] or status.get("phase") != "Ready"
            or not meta.get("generation") or status.get("observedGeneration") != meta["generation"]
            or access.get("credentialVerified") is not True or access.get("robotId") != robot_id
            or access.get("robotCredentialRef") != reference
            or reference != "credential://harbor/compocv/" + slot_id):
        raise PermissionError("dedicated verified CompoCV instance required")
    owned = {"credentials.re8ch.com/" + key: value for key, value in {
        "provider": "harbor", "tenant": "compocv", "project": "compocv",
        "type": "robot", "plan": "build-push", "instance-uid": uid}.items()}
    origin = source["metadata"]
    if (origin.get("uid") != pins["sourceUID"] or origin.get("resourceVersion") != pins["sourceVersion"]
            or origin.get("namespace") != "credential-broker" or origin.get("name") != "harbor-" + slot_id
            or origin.get("deletionTimestamp") or source.get("type") != "Opaque"
            or any(origin.get("labels", {}).get(k) != v for k, v in owned.items())):
        raise PermissionError("promotion source identity changed")
    # No target GET or create. The owner pins the reviewed slot revision. JSON Patch
    # tests run atomically before the update, including on a retry after a restart.
    owned["credentials.re8ch.com/repository"] = "processor-compocv-api"
    checks = [("/metadata/uid", pins["targetUID"]), ("/metadata/resourceVersion", pins["targetVersion"]),
              ("/metadata/labels", owned), ("/type", "Opaque"),
              ("/data", {"pending": "MQ=="})]
    patch = [{"op": "test", "path": path, "value": value} for path, value in checks]
    data = {key: source["data"][key] for key in ("username", "password")}
    data["binding-ref"] = base64.b64encode(reference.encode()).decode()
    patch.append({"op": "replace", "path": "/data", "value": data})
    _promotion_attempt = window
    try:
        kube.request("PATCH", PROMOTION_PATH, patch, "application/json-patch+json")
    except Exception:
        raise RuntimeError("promotion projection not confirmed; require owner review") from None
    LOG.info("Dedicated CompoCV promotion slot projected")


def reconcile_harbor_robot(kube, instance: dict[str, Any], client: HarborClient, *, workload_pull=False) -> dict[str, Any]:
    """Give a tenant build or pull access without binding a human account."""
    spec, meta = instance["spec"], instance["metadata"]
    tenant, project, plan = spec["tenantRef"], spec["parameters"]["project"], spec["plan"]
    if plan not in {"pull", "build-push"} or project != control.harbor_project(tenant):
        raise PermissionError("tenant robot plan or project is invalid")
    quota = spec["parameters"]["quotaGiB"]
    if workload_pull:
        if plan != "build-push":
            raise PermissionError("only a build instance needs a separate pull robot")
        plan = "pull"
    slot = "workload-pull" if workload_pull else "tenant-robot"
    credential_id = uuid.uuid5(uuid.NAMESPACE_URL, f"harbor:{tenant}:{meta['uid']}:{slot}").hex
    secret_name = f"harbor-{credential_id}"
    reference = f"credential://harbor/{tenant}/{credential_id}"
    description = f"RE8CH tenant-owned robot for {meta['uid']}"
    existing = None
    try:
        existing = kube.get("secrets", secret_name, "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    previous = (instance.get("status") or {}).get("access") or {}
    if workload_pull:
        previous = {key: previous[field] for key, field in (
            ("robotId", "pullRobotId"), ("robotCredentialRef", "pullRobotCredentialRef")
        ) if previous.get(field) is not None}
    if existing is None and (previous.get("robotId") or previous.get("robotCredentialRef")):
        raise RuntimeError("existing Harbor binding missing; restore it before reconciliation")
    observer = project_observer(kube, project) if existing is not None or workload_pull else None
    if workload_pull and observer is not None and existing is None:
        # Observer-managed projects require owner enrollment before a workload pull can be verified.
        return {"credentialVerified": False}
    if observer is not None:
        verify_observed_project(observer, project, quota)
    else:
        live = client.find_project(project)
        if not live:
            client.create_project(project, quota)
            live = client.find_project(project)
        if not live or (live.get("metadata") or {}).get("public") not in {"false", False}:
            raise RuntimeError("private Harbor project could not be verified")
        client.ensure_project_quota(int(live["project_id"]), quota)

    old_id = None
    def verify_scope(row, robot_id, username, *, existing_binding=False):
        permissions = row.get("permissions") or []
        if (type(row.get("id")) is not int or row["id"] != robot_id or robot_id <= 0
                or not username or row.get("name") != username or row.get("description") != description
                or row.get("level") != "project" or len(permissions) != 1
                or permissions[0].get("kind") != "project" or permissions[0].get("namespace") != project):
            raise PermissionError("Harbor robot identity or project mismatch")
        entries = permissions[0].get("access") or []
        access = {(item.get("resource"), item.get("action")) for item in entries}
        legacy = existing_binding and plan == "build-push" and access == set(LEGACY_BUILD)
        restore = (existing_binding and row.get("disable") is True
                   and robot_id in ((instance.get("status") or {}).get("suspendedRobotIds") or []))
        # Harbor v2.15.1 Policy.GetEffect defaults an omitted or empty effect to allow.
        if ((row.get("disable") is not False and not restore)
                or len(access) != len(entries) or any(item.get("effect", "") not in ("", "allow") for item in entries)
                or (access != set(ROBOT_ACCESS[plan]) and not legacy)):
            raise PermissionError("Harbor robot scope or status mismatch; review the existing binding")
        return legacy or restore

    def expiry_of(row):
        expiry = row.get("expires_at")
        if type(expiry) is not int or (expiry != -1 and expiry <= 0):
            raise RuntimeError("invalid Harbor robot expiry")
        return expiry

    if existing is not None:
        labels = existing.get("metadata", {}).get("labels", {})
        if any(labels.get(f"credentials.re8ch.com/{key}") != value for key, value in
               {"provider": "harbor", "tenant": tenant, "project": project, "type": "robot",
                "instance-uid": meta["uid"], "plan": plan}.items()):
            raise PermissionError("tenant robot credential ownership does not match")
        data = existing.get("data") or {}
        if not all(data.get(key) for key in ("username", "password", "project", "robot_id")):
            raise RuntimeError("tenant robot credential is incomplete")
        old_material = {key: base64.b64decode(data[key], validate=True).decode()
                        for key in ("username", "password", "project", "robot_id")}
        old_id = int(old_material["robot_id"])
        # Transport, authentication and policy failures must never authorize issuance.
        robot = (observer or client).robot(old_id)
        username = old_material["username"]
        if (old_material["project"] != project or previous.get("robotId", old_id) != old_id
                or previous.get("robotCredentialRef", reference) != reference):
            raise PermissionError("Harbor robot binding mismatch")
        repair = verify_scope(robot, old_id, username, existing_binding=True)
        expiry = expiry_of(robot)
        if expiry == -1 or expiry > int(time.time()) + 86400:
            if repair:
                if not robot["disable"]:
                    client.probe_robot_credential(username, old_material["password"], project)
                client.reconcile_robot_access(robot, project, plan)
                updated = (observer or client).robot(old_id)
                verify_scope(updated, old_id, username)
                if expiry_of(updated) != expiry:
                    raise PermissionError("Harbor robot expiry changed during reconciliation")
            client.probe_robot_credential(username, old_material["password"], project, artifacts=plan == "build-push")
            if not workload_pull and not repair and plan == "build-push" and expiry != -1:
                project_verified_compocv(kube, instance, existing, reference, old_id)
            return {"project": project, "robotCredentialRef": reference, "robotId": old_id,
                    "quotaGiB": quota, "credentialVerified": True,
                    "credentialMaterialReturned": False}

    # Harbor enforces unique names. Ambiguous retries target the same issuance slot.
    name = f"tenant-{credential_id[:16]}-{old_id or 0}"
    robot, token = client.create_robot(project, name, plan, spec["parameters"]["robotDurationDays"],
                                       description=description)
    robot_id = int(robot["id"])
    material = {"username": str(robot["name"]), "password": token, "project": project, "robot_id": str(robot_id)}
    labels = {"credentials.re8ch.com/provider": "harbor", "credentials.re8ch.com/tenant": tenant,
              "credentials.re8ch.com/project": project, "credentials.re8ch.com/type": "robot",
              "credentials.re8ch.com/instance-uid": meta["uid"], "credentials.re8ch.com/plan": plan}
    try:
        created = client.robot(robot_id)
        verify_scope(created, robot_id, material["username"])
        if expiry_of(created) <= int(time.time()):
            raise RuntimeError("new Harbor robot must have a future expiry")
        client.probe_robot_credential(material["username"], material["password"], project, artifacts=plan == "build-push")
        if existing:
            kube.patch("secrets", secret_name, {"metadata": {"labels": labels}, "stringData": material},
                       "credential-broker", "api/v1")
        else:
            kube.create("secrets", {"apiVersion": "v1", "kind": "Secret",
                                    "metadata": {"name": secret_name, "namespace": "credential-broker", "labels": labels},
                                    "type": "Opaque", "stringData": material}, "credential-broker", "api/v1")
    except Exception:
        client.disable_robot(robot_id, True)
        raise
    if old_id and old_id != robot_id:
        client.disable_robot(old_id, True)
    return {"project": project, "robotCredentialRef": reference, "robotId": robot_id,
            "quotaGiB": quota, "credentialVerified": True,
            "credentialMaterialReturned": False}


def project_catalog_pull(kube, instance, pull):
    """Project only the verified pull slot associated with this Catalog registry."""
    meta, spec = instance["metadata"], instance["spec"]
    tenant, namespace = spec["tenantRef"], meta["namespace"]
    name = "catalog-registry-pull"
    uid = meta["uid"]
    slot = uuid.uuid5(uuid.NAMESPACE_URL, f"harbor:{tenant}:{uid}:workload-pull").hex
    if (meta["name"] != tenant + "-build" or namespace != tenant + "-default"
            or meta.get("deletionTimestamp") or spec["plan"] != "build-push"
            or meta["labels"]["tenancy.re8ch.com/tenant"] != tenant
            or pull["robotCredentialRef"] != f"credential://harbor/{tenant}/{slot}"
            or pull["credentialVerified"] is not True):
        raise PermissionError("invalid Catalog pull projection")
    source = kube.get("secrets", "harbor-" + slot, "credential-broker", "api/v1")
    project = control.harbor_project(tenant)
    labels = source["metadata"]["labels"]
    expected = {"tenant": tenant, "provider": "harbor", "project": project,
                "instance-uid": uid, "plan": "pull", "type": "robot"}
    if any(labels.get("credentials.re8ch.com/" + k) != v for k, v in expected.items()):
        raise PermissionError("unverified pull source")
    data = {k: base64.b64decode(source["data"][k], validate=True)
            for k in ("project", "robot_id", "username", "password")}
    if (data["project"] != project.encode() or data["robot_id"] != str(pull["robotId"]).encode()
            or not data["username"] or not data["password"]):
        raise PermissionError("pull identity mismatch")
    project_pull_config(kube, meta, "registry.re8ch.com", data["username"], data["password"])


def project_pull_config(kube, meta, registry, username, password):
    namespace, uid, name = meta["namespace"], meta["uid"], "catalog-registry-pull"
    auth = base64.b64encode(username + b":" + password).decode()
    config = json.dumps({"auths": {registry: {"auth": auth}}}).encode()
    key = ".dockerconfigjson"
    value = base64.b64encode(config).decode()
    owner = {"apiVersion": f"{control.GROUP}/{control.VERSION}", "kind": "TenantServiceInstance",
             "name": meta["name"], "uid": uid}
    manifest = {"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/dockerconfigjson",
                "metadata": {"name": name, "namespace": namespace, "ownerReferences": [owner]},
                "data": {key: value}}
    try:
        current = kube.get("secrets", name, namespace, "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    else:
        if current["metadata"].get("ownerReferences") != [owner] or current["type"] != manifest["type"]:
            raise PermissionError("pull destination ownership mismatch")
        if current["data"] == manifest["data"]:
            return
        manifest["metadata"]["resourceVersion"] = current["metadata"]["resourceVersion"]
    path = f"/api/v1/namespaces/{namespace}/secrets/{name}?fieldManager=catalog-pull-projection"
    observed = kube.request("PATCH", path, manifest, "application/apply-patch+yaml")
    if observed.get("data") != manifest["data"] or observed["metadata"].get("ownerReferences") != [owner]:
        raise RuntimeError("pull projection not confirmed")


def broker_secret(kube, name):
    try:
        return kube.get("secrets", name, "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    return None


def store_workload_slot(kube, name, current, tenant, uid, plan, values):
    labels = {"credentials.re8ch.com/" + key: value for key, value in
              {"tenant": tenant, "provider": "harbor", "instance-uid": uid, "plan": plan}.items()}
    body = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "labels": labels},
            "type": "Opaque", "stringData": values}
    if current is None:
        kube.create("secrets", body, "credential-broker", "api/v1")
    else:
        previous = current["metadata"]["labels"]
        for key, value in labels.items():
            if key != "credentials.re8ch.com/plan" and previous.get(key) != value:
                raise PermissionError("workload slot ownership conflict")
        if previous == labels and all(current["data"].get(k) == base64.b64encode(v.encode()).decode()
                                      for k, v in values.items()):
            return
        body["metadata"]["resourceVersion"] = current["metadata"]["resourceVersion"]
        kube.patch("secrets", name, body, "credential-broker", "api/v1")


def project_supplier(kube):
    source = kube.get("tenantserviceinstances", "re8ch-build-registry", "re8ch-default")
    meta, spec, status = source["metadata"], source["spec"], source.get("status") or {}
    access = status.get("access") or {}
    slot = uuid.uuid5(uuid.NAMESPACE_URL, f"harbor:re8ch:{meta['uid']}:tenant-robot").hex
    ref = "credential://harbor/re8ch/" + slot
    if (spec["tenantRef"] != "re8ch" or spec["serviceClass"] != "registry.harbor.v1"
            or spec["plan"] != "build-push" or spec["lifecycle"] != "Requested"
            or meta.get("deletionTimestamp") or status.get("phase") != "Ready"
            or status.get("observedGeneration") != meta["generation"] or access.get("project") != "re8ch"
            or access.get("credentialVerified") is not True or access.get("robotCredentialRef") != ref):
        raise PermissionError("verified workload supplier required")
    name = "harbor-workloads-supplier"
    store_workload_slot(kube, name, broker_secret(kube, name), "re8ch", meta["uid"], "workload-supplier",
                        {"credentialRef": ref})


def shared_catalog_registry(kube, instance):
    meta, spec = instance["metadata"], instance["spec"]
    tenant, uid, namespace = spec["tenantRef"], meta["uid"], meta["namespace"]
    if (meta["name"] != tenant + "-build" or tenant == "supplier" or namespace != tenant + "-default"
            or spec["plan"] != "build-push" or spec["parameters"].get("identityUserRef")):
        return False
    prior = instance.get("status") or {}
    access = prior.get("access") or {}
    if access.get("registryMode") != "shared":
        if prior.get("phase") == "Ready" or access.get("robotId") or access.get("robotCredentialRef"):
            return False
        dedicated = uuid.uuid5(uuid.NAMESPACE_URL, f"harbor:{tenant}:{uid}:tenant-robot").hex
        if broker_secret(kube, "harbor-" + dedicated) is not None:
            return False
    name = "harbor-workloads-" + tenant
    current = broker_secret(kube, name)
    lifecycle = spec["lifecycle"]
    active = lifecycle == "Requested" and not meta.get("deletionTimestamp")
    if active:
        try:
            control.require_tenant_grant(tenant, "registry.harbor.v1")
            project_supplier(kube)
        except PermissionError:
            if current:
                revoke_workload_slot(kube, name, current, tenant, uid)
            raise
        if current and current["metadata"]["labels"].get("credentials.re8ch.com/plan") == "workload-pull":
            password = base64.b64decode(current["data"]["password"], validate=True).decode()
            if not password:
                raise ValueError("invalid pull credential")
        else:
            password = secrets.token_urlsafe(32)
        store_workload_slot(kube, name, current, tenant, uid, "workload-pull",
                            {"username": tenant, "password": password})
        project_pull_config(kube, meta, "workload-images.service.re8ch.com", tenant.encode(), password.encode())
        phase = "Ready"
    elif lifecycle in {"Suspended", "Deleting"}:
        if current:
            revoke_workload_slot(kube, name, current, tenant, uid)
        phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
    else:
        raise PermissionError("invalid shared registry lifecycle")
    status = {"registryMode": "shared", "project": "re8ch", "repositoryPrefix": "workloads/" + tenant,
              "credentialVerified": active, "pullCredentialVerified": active, "credentialMaterialReturned": False,
              "pullSecretName": "catalog-registry-pull", "pullSecretNamespace": namespace}
    kube.patch_status("tenantserviceinstances", meta["name"], {
        "observedGeneration": meta.get("generation", 1), "phase": phase, "access": status, "reason": None,
        "conditions": [control.condition("Ready", active, "WorkloadPullReady" if active else "WorkloadPullRevoked")]}, namespace)
    return True


def revoke_workload_slot(kube, name, current, tenant, uid):
    if current["metadata"]["labels"].get("credentials.re8ch.com/plan") != "revoked":
        store_workload_slot(kube, name, current, tenant, uid, "revoked",
                            {"username": tenant, "password": secrets.token_urlsafe(32)})


def revoke_harbor(kube, instance: dict[str, Any], client: HarborClient) -> list[int]:
    tenant = instance["spec"]["tenantRef"]
    project = instance["spec"]["parameters"]["project"]
    if project != control.harbor_project(tenant):
        raise PermissionError("Harbor project is outside the tenant")
    suspended = set(instance.get("status", {}).get("suspendedRobotIds") or [])
    own_robot = not instance["spec"]["parameters"].get("identityUserRef")
    own_description = f"RE8CH tenant-owned robot for {instance['metadata']['uid']}"
    robots = client.robots()
    def owned(robot):
        permissions = robot.get("permissions") or []
        if robot.get("level") != "project" or not permissions or any(item.get("namespace") != project for item in permissions):
            return False
        description = str(robot.get("description") or "")
        return description == own_description if own_robot else not description.startswith("RE8CH tenant-owned robot for ")
    suspended &= {int(robot["id"]) for robot in robots if owned(robot)}
    for robot in robots:
        if not owned(robot):
            continue
        robot_id = int(robot["id"])
        if not robot.get("disable"):
            suspended.add(robot_id)
    # Persist the exact restore set before changing the provider. A crash after
    # revocation must not lose which robots were active before suspension.
    kube.patch_status("tenantserviceinstances", instance["metadata"]["name"], {"phase": "Revoking", "suspendedRobotIds": sorted(suspended)}, instance["metadata"]["namespace"])
    for robot in robots:
        if int(robot.get("id") or 0) in suspended and not robot.get("disable"):
            client.disable_robot(int(robot["id"]), True)
    login = None
    if not own_robot:
        catalog = json.loads(kube.get("configmaps", "harbor-tenant-catalog", "ai-operations", "api/v1")["data"]["harbor-tenants.json"])["tenants"]
        login = desired_tenant(tenant, catalog.get(tenant))["username"]
    if login:
        for member in client.project_members(project):
            if (member.get("entity_name") or (member.get("entity") or {}).get("entity_name")) == login:
                client.remove_project_member(project, int(member["id"]))
        if any((member.get("entity_name") or (member.get("entity") or {}).get("entity_name")) == login for member in client.project_members(project)):
            raise RuntimeError("Harbor human project membership could not be revoked")
    if any(owned(robot) and not robot.get("disable") for robot in client.robots()):
        raise RuntimeError("Harbor project robot access could not be revoked")
    return sorted(suspended)


def grafana_machine_identity(instance, org_id):
    if org_id is not None and org_id <= 1:
        raise PermissionError("Main Org cannot be assigned to a tenant")
    tenant, uid = instance["spec"]["tenantRef"], instance["metadata"]["uid"]
    identifier = uuid.uuid5(uuid.NAMESPACE_URL, f"grafana:{tenant}:{uid}:api").hex
    return {
        "identifier": identifier, "secretName": "grafana-" + identifier,
        "accountName": "siren-" + identifier,
        "reference": f"credential://grafana/{tenant}/{identifier}",
        "labels": {"credentials.re8ch.com/provider": "grafana", "credentials.re8ch.com/tenant": tenant,
                   "credentials.re8ch.com/type": "service-account", "credentials.re8ch.com/instance": uid},
    }


def grafana_machine_secret(kube, identity, org_id):
    return _grafana_machine_record(kube, identity, org_id)[1]


def _grafana_machine_record(kube, identity, org_id):
    try:
        secret = kube.get("secrets", identity["secretName"], "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, None
        raise
    if any(secret.get("metadata", {}).get("labels", {}).get(k) != v for k, v in identity["labels"].items()):
        raise PermissionError("Grafana machine credential ownership differs")
    try:
        material = {k: base64.b64decode(v, validate=True).decode() for k, v in secret.get("data", {}).items()}
        account_id = int(material.get("serviceAccountId") or 0)
        project = int(material.get("project") or 0)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise PermissionError("Grafana machine credential material is invalid") from exc
    if (project <= 1 or material.get("project") != str(project)
            or (org_id is not None and project != org_id)
            or material.get("accountName") != identity["accountName"]
            or (material.get("serviceAccountId") and account_id <= 0)):
        raise PermissionError("Grafana machine credential binding differs")
    state = material.get("state")
    if state is None and "issuanceId" not in material:
        # Existing complete broker records predate issuance intents.
        state = "ready"
    elif not re.fullmatch(r"[0-9a-f]{32}", material.get("issuanceId", "")):
        raise PermissionError("Grafana machine issuance identity is invalid")
    if state == "allocating" and not material.get("token"):
        return secret, material
    if state != "ready" or account_id <= 0 or not material.get("token"):
        raise PermissionError("Grafana machine credential binding differs")
    return secret, material


def _persist_grafana_machine_record(kube, identity, org_id, material, previous=None):
    name = identity["secretName"]
    try:
        if previous is None:
            kube.create("secrets", {"apiVersion": "v1", "kind": "Secret", "metadata": {
                "name": name, "namespace": "credential-broker", "labels": identity["labels"]},
                "type": "Opaque", "stringData": material}, "credential-broker", "api/v1")
        else:
            kube.patch("secrets", name, {
                "metadata": {"resourceVersion": previous["metadata"]["resourceVersion"]},
                "stringData": material}, "credential-broker", "api/v1")
    except Exception:
        record, observed = _grafana_machine_record(kube, identity, org_id)
        if observed != material:
            raise
        return record
    record, observed = _grafana_machine_record(kube, identity, org_id)
    if observed != material:
        raise RuntimeError("Grafana machine issuance could not be read back")
    return record


def grafana_machine_account(client, identity, org_id):
    rows = client.request("GET", "/api/serviceaccounts/search?query=" + identity["accountName"], org_id=org_id)
    accounts = rows.get("serviceAccounts")
    if not isinstance(accounts, list) or rows.get("totalCount") != len(accounts):
        raise RuntimeError("Grafana machine account lookup is incomplete")
    exact = [a for a in accounts if a.get("name") == identity["accountName"]]
    if len(exact) > 1:
        raise PermissionError("Grafana machine identity is ambiguous")
    return exact[0] if exact else None


def check_grafana_machine_account(account, identity, org_id, *, expected_id=None, require_viewer=True, require_name=True):
    if (not account or int(account.get("id") or 0) <= 0
            or (require_name and account.get("name") != identity["accountName"])
            or account.get("orgId") != org_id or (expected_id is not None and account.get("id") != expected_id)
            or (require_viewer and account.get("role") != "Viewer")):
        raise PermissionError("Grafana machine account scope differs")


def grafana_machine_access(kube, instance, client, org_id):
    identity = grafana_machine_identity(instance, org_id)
    material = grafana_machine_secret(kube, identity, org_id)
    if material is not None:
        if material.get("state") == "allocating":
            raise PermissionError("Grafana machine issuance is pending; explicit recovery required")
        account_id = int(material["serviceAccountId"])
    else:
        if grafana_machine_account(client, identity, org_id):
            raise PermissionError("Grafana machine account lacks its owned credential; explicit recovery required")
        material = {"state": "allocating", "issuanceId": uuid.uuid4().hex,
                    "project": str(org_id), "accountName": identity["accountName"]}
        record = _persist_grafana_machine_record(kube, identity, org_id, material)
        account = client.request("POST", "/api/serviceaccounts", {"name": identity["accountName"], "role": "Viewer", "isDisabled": False}, org_id=org_id)
        # Validate the returned owner and role before granting it a token.
        check_grafana_machine_account(account, identity, org_id)
        account_id = int(account["id"])
        material["serviceAccountId"] = str(account_id)
        record = _persist_grafana_machine_record(kube, identity, org_id, material, record)
        token = client.request("POST", f"/api/serviceaccounts/{account_id}/tokens", {"name": identity["identifier"]}, org_id=org_id)
        if not isinstance(token.get("key"), str) or not token["key"]:
            raise RuntimeError("Grafana machine token is unavailable")
        material.update(state="ready", token=token["key"])
        _persist_grafana_machine_record(kube, identity, org_id, material, record)
    actual = client.request("GET", f"/api/serviceaccounts/{account_id}", org_id=org_id)
    check_grafana_machine_account(actual, identity, org_id, expected_id=account_id)
    if actual.get("isDisabled"):
        client.request("PATCH", f"/api/serviceaccounts/{account_id}", {"isDisabled": False}, org_id=org_id)
        actual = client.request("GET", f"/api/serviceaccounts/{account_id}", org_id=org_id)
        check_grafana_machine_account(actual, identity, org_id, expected_id=account_id)
        if actual.get("isDisabled"):
            raise RuntimeError("Grafana machine account resume was not observed")
    scoped = GrafanaAdmin(client.base_url, "", "", client.opener)
    scoped.authorization = "Bearer " + material["token"]
    principal = scoped.request("GET", "/api/user")
    if (principal.get("id") != account_id or principal.get("orgId") != org_id
            or principal.get("isGrafanaAdmin") is not False):
        raise PermissionError("Grafana machine token principal differs")
    if scoped.request("GET", "/api/org").get("id") != org_id:
        raise PermissionError("Grafana machine token organization differs")
    try:
        scoped.request("GET", "/api/orgs/1")
    except GrafanaHTTPError as exc:
        if exc.status not in {403, 404}:
            raise
    else:
        raise PermissionError("Grafana machine token has global organization access")
    return {"authentication": "service-account", "apiRole": "Viewer", "apiCredentialRef": identity["reference"],
            "serviceAccountId": account_id}


def revoke_grafana_machine(kube, instance, client, org_id):
    identity = grafana_machine_identity(instance, org_id)
    material = grafana_machine_secret(kube, identity, org_id)
    if material is None:
        return False
    _revoke_grafana_machine(client, identity, org_id, material)
    return True


def _revoke_grafana_machine(client, identity, org_id, material):
    if not material.get("serviceAccountId"):
        if grafana_machine_account(client, identity, org_id) is not None:
            raise RuntimeError("Grafana machine cleanup pending; native account ID was not pinned")
        return
    account_id = int(material["serviceAccountId"])
    try:
        account = client.request("GET", f"/api/serviceaccounts/{account_id}", org_id=org_id)
    except GrafanaHTTPError as exc:
        if exc.status == 404:
            return
        raise
    # The owned broker record pins the ID in this org, even after name or role drift.
    check_grafana_machine_account(account, identity, org_id, expected_id=account_id,
                                  require_viewer=False, require_name=False)
    client.request("PATCH", f"/api/serviceaccounts/{account_id}", {"isDisabled": True}, org_id=org_id)
    observed = client.request("GET", f"/api/serviceaccounts/{account_id}", org_id=org_id)
    check_grafana_machine_account(observed, identity, org_id, expected_id=account_id,
                                  require_viewer=False, require_name=False)
    if not observed.get("isDisabled"):
        raise RuntimeError("Grafana machine account revocation was not observed")


class FederationBinding(NamedTuple):
    issuer: str
    subject: str
    org: int
    user: int


def align_siren(expected: FederationBinding, viewer: bool, receipt: FederationBinding | None,
                previous: FederationBinding | None) -> FederationBinding | None:
    """Refinement of contracts/siren/Federation.lean. Inputs are trusted connector facts."""
    if (expected.issuer and expected.subject and expected.org > 1 and expected.user > 0
            and viewer is True and receipt == expected and previous in (None, expected)):
        return expected
    return None


def siren_viewer_dashboard(client, instance, organization, email, sources, *,
                           verified_receipt: FederationBinding | None = None):
    """Only use existing Viewer membership. Never adopt an account or grant a role."""
    org_id = organization["id"]
    namespace = instance["metadata"]["namespace"]
    tenant = instance["spec"]["tenantRef"]
    if (org_id <= 1 or tenant != "re8ch" or namespace != control.runtime_namespace(tenant)
            or organization.get("name") != auto_grafana_name(tenant, namespace)):
        raise PermissionError("Siren organization mismatch")
    app, kube = [auto_metrics_id(tenant, namespace, kind) for kind in ("app", "kube")]
    if not {app, kube} <= sources:
        raise PermissionError("Siren metrics bindings missing")
    identity = oauth_web_identity(instance["spec"]["parameters"]["identityUserRef"], email)
    if not email or "@" not in email:
        raise PermissionError("Siren identity email missing")
    user = client.user(email)
    if not user:
        return identity, GRAFANA_URL
    user_id = user.get("id")
    if (type(user_id) is not int or user_id <= 0 or user.get("isDisabled")
            or user.get("isGrafanaAdmin") or user.get("isServiceAccount")
            or not isinstance(user.get("login"), str) or not user["login"].strip()
            or str(user.get("email", "")).casefold() != email.casefold()):
        raise PermissionError("Siren native user mismatch")
    members = client.request("GET", f"/api/orgs/{org_id}/users")
    matches = [m for m in members if m.get("userId") == user_id]
    if not matches:
        return identity, GRAFANA_URL
    if (len(matches) != 1 or matches[0].get("role") != "Viewer"
            or matches[0].get("orgId") != org_id
            or matches[0].get("isDisabled") or matches[0].get("login") != user["login"]
            or str(matches[0].get("email", "")).casefold() != email.casefold()):
        raise PermissionError("Siren native Viewer mismatch")
    prior = ((instance.get("status") or {}).get("access") or {}).get("webIdentity") or {}
    binding = {"organizationId": org_id, "userId": user_id, "role": "Viewer"}
    expected = FederationBinding(identity["issuer"], identity["subjectRef"], org_id, user_id)
    previous = None
    if prior.get("nativeMembership"):
        old = prior["nativeMembership"]
        previous = FederationBinding(prior.get("issuer"), prior.get("subjectRef"),
                                     old.get("organizationId"), old.get("userId"))
        if old != binding or previous != expected:
            raise PermissionError("Siren identity binding changed")
    # Grafana 13 lookup returns a profile, not the external auth ID. Even a
    # matching Viewer may only see existing Org content via Grafana's own ACL.
    # Do not manufacture an OAuth receipt from login, email or prior status.
    if align_siren(expected, True, verified_receipt, previous) is not None:
        identity["nativeMembership"] = binding
    elif previous is not None or verified_receipt is not None:
        raise PermissionError("Siren federation receipt unavailable for prior binding")
    uid = "siren-tenant-overview"
    panels = [
        (app, "Scrape targets up", "sum(up)"),
        (kube, "Ready pods", 'sum(kube_pod_status_ready{condition="true"})'),
        (kube, "Container restarts / hour", "sum(increase(kube_pod_container_status_restarts_total[1h]))"),
        (kube, "Unavailable replicas", "sum(kube_deployment_status_replicas_unavailable)"),
    ]
    dashboard = {"uid": uid, "title": "Siren · Tenant overview", "editable": False,
                 "schemaVersion": 39, "graphTooltip": 1, "time": {"from": "now-6h", "to": "now"},
                 "panels": [{"id": i+1, "type": "timeseries", "title": title,
                             "gridPos": {"x": i%2*12, "y": i//2*9, "w": 12, "h": 9},
                             "datasource": {"type": "prometheus", "uid": source},
                             "targets": [{"refId": "A", "expr": expr, "range": True}]}
                            for i, (source, title, expr) in enumerate(panels)]}
    path = "/api/dashboards/uid/" + uid
    actual = client.request("GET", path, org_id=org_id, missing_ok=True)
    if actual is None:
        client.request("POST", "/api/dashboards/db", {"dashboard": dashboard, "overwrite": False}, org_id=org_id)
        actual = client.request("GET", path, org_id=org_id)
    observed = actual["dashboard"]
    if any(observed.get(k) != v for k, v in dashboard.items()):
        raise PermissionError("Siren dashboard conflicts with tenant content")
    return identity, f"{GRAFANA_URL}/d/{uid}/siren-tenant-overview?orgId={org_id}"


def reconcile_grafana(kube, instance: dict[str, Any], client: GrafanaAdmin, identity_email: str) -> dict[str, Any]:
    tenant = instance["spec"]["tenantRef"]
    auto = not os.getenv("GRAFANA_TENANT_BINDINGS_JSON")
    if auto:
        if instance["spec"]["plan"] != "viewer":
            raise PermissionError("automatic Grafana machine access supports the viewer plan only")
        org_id, bindings = ensure_auto_grafana_scope(kube, instance, client)
    else:
        config = tenant_config(tenant)
        org_id = int(config["orgId"])
        bindings = config.get("datasourceBindings") or {}
    if org_id == 1:
        raise PermissionError("Main Org cannot be assigned to a tenant")
    organization = client.request("GET", f"/api/orgs/{org_id}")
    if not organization or int(organization.get("id", 0)) != org_id:
        raise RuntimeError("Grafana tenant organization is unavailable")
    parameters = instance["spec"]["parameters"]
    datasources = client.request("GET", "/api/datasources", org_id=org_id)
    visible = {item.get("uid") for item in datasources}
    requested = set(bindings) if auto else set(parameters["datasourceRefs"])
    # Grafana viewers can query every datasource in their Org, regardless of
    # datasourceRefs on the service instance. Attest the entire Org before
    # granting membership, including the server-side vmauth identity.
    if not requested or visible != set(bindings) or not requested <= visible:
        revoke_grafana(instance, client, kube=kube)
        raise PermissionError("Grafana tenant datasource scope is unavailable or unsafe")
    for uid, binding in bindings.items():
        datasource = client.request("GET", "/api/datasources/uid/" + urllib.parse.quote(uid, safe=""), org_id=org_id)
        if (datasource.get("orgId") != org_id or datasource.get("type") != "prometheus"
                or datasource.get("access") != "proxy" or datasource.get("url") != binding.get("url")
                or not datasource.get("basicAuth") or datasource.get("basicAuthUser") != binding.get("basicAuthUser")
                or not (datasource.get("secureJsonFields") or {}).get("basicAuthPassword")):
            revoke_grafana(instance, client, kube=kube)
            raise PermissionError("Grafana tenant datasource authentication or boundary is unsafe")
    folders = client.request("GET", "/api/folders", org_id=org_id)
    requested_folders = set(parameters["folderRefs"])
    if not requested_folders <= {item.get("uid") for item in folders}:
        raise PermissionError("Grafana tenant folder scope is unavailable")
    if auto:
        web = oauth_web_identity(parameters["identityUserRef"], identity_email)
        url = GRAFANA_URL
        if tenant == "re8ch" and instance["metadata"]["name"] == "re8ch-grafana":
            web, url = siren_viewer_dashboard(client, instance, organization, identity_email, visible)
        machine = grafana_machine_access(kube, instance, client, org_id)
        return {"organizationId": org_id, **machine, "webIdentity": web,
                "webUrl": url, "datasourceRefs": sorted(requested), "credentialMaterialReturned": False}
    login, email = parameters["humanLogin"], identity_email
    user = client.user(login)
    reference = instance.get("status", {}).get("humanCredentialRef")
    password = None
    if not user:
        reference, password = managed_credential(kube, instance, "grafana", str(org_id), login)
    elif not reference:
        if str(user.get("email") or "").lower() != email.lower():
            raise PermissionError("existing Grafana human account identity does not match")
        reference, password = managed_credential(kube, instance, "grafana", str(org_id), login, create_if_missing=False)
        if not reference and previously_managed_account(kube, instance, login):
            reference, password = managed_credential(kube, instance, "grafana", str(org_id), login)
            client.reset_user_password(int(user["id"]), password or "")
    if not reference:
        raise RuntimeError("existing Grafana human account requires credential adoption")
    client.ensure_human(org_id, login, email, "Viewer" if instance["spec"]["plan"] == "viewer" else "Editor", password)
    return {"organizationId": org_id, "humanLogin": login, "humanCredentialRef": reference,
            "webIdentity": oauth_web_identity(instance["spec"]["parameters"]["identityUserRef"], identity_email),
            "webUrl": GRAFANA_URL, "datasourceRefs": sorted(requested), "credentialMaterialReturned": False}


def revoke_grafana(instance: dict[str, Any], client: GrafanaAdmin, *, kube=None) -> None:
    tenant = instance["spec"]["tenantRef"]
    access = (instance.get("status") or {}).get("access") or {}
    identity = grafana_machine_identity(instance, None)
    if kube is not None:
        material = grafana_machine_secret(kube, identity, None)
        if material is not None:
            _revoke_grafana_machine(client, identity, int(material["project"]), material)
            return
    if access.get("authentication") == "service-account":
        raise PermissionError("Grafana machine revocation requires its owned credential record")
    if not os.getenv("GRAFANA_TENANT_BINDINGS_JSON"):
        org = auto_org(client, tenant, instance["metadata"]["namespace"], create=False)
        if org and grafana_machine_account(client, identity, int(org["id"])) is not None:
            raise RuntimeError("Grafana machine cleanup pending; owned credential record is missing")
        return
    org_id = int(access.get("organizationId") or tenant_config(tenant)["orgId"])
    if org_id <= 1:
        raise PermissionError("Main Org cannot be assigned to a tenant")
    login = instance["spec"]["parameters"]["humanLogin"]
    user = client.user(login)
    if not user:
        return
    user_id = int(user["id"])
    members = client.request("GET", f"/api/orgs/{org_id}/users")
    if any(int(item.get("userId") or item.get("userID") or 0) == user_id for item in members):
        client.request("DELETE", f"/api/orgs/{org_id}/users/{user_id}")
    remaining = client.request("GET", f"/api/orgs/{org_id}/users")
    if any(int(item.get("userId") or item.get("userID") or 0) == user_id for item in remaining):
        raise RuntimeError("Grafana tenant organization membership could not be revoked")


def reconcile_instance(kube, instance: dict[str, Any], harbor_factory=harbor_client, grafana_factory=grafana_client,
                       identity_factory=identity_store, litellm_factory=litellm_client,
                       stalwart_factory=stalwart_client, cubesandbox_factory=cubesandbox_client) -> None:
    spec, meta = instance["spec"], instance["metadata"]
    service_class = spec.get("serviceClass")
    if service_class not in control.PROVIDER_SERVICE_CLASSES:
        return
    namespace, tenant = meta["namespace"], spec["tenantRef"]
    if meta.get("labels", {}).get("tenancy.re8ch.com/tenant") != tenant:
        raise PermissionError("service instance tenant label does not match")
    control.KUBE = kube
    lifecycle = spec.get("lifecycle")
    if (lifecycle == "Deleting" and (instance.get("status") or {}).get("phase") == "Deleted"
            and (instance.get("status") or {}).get("observedGeneration") == meta.get("generation", 1)):
        return
    if service_class == "application.agent-rendering.v1":
        if lifecycle in {"Suspended", "Deleting"}:
            phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
            kube.patch_status("tenantserviceinstances", meta["name"], {
                "observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None,
                "access": (instance.get("status") or {}).get("access"),
                "conditions": [control.condition("Ready", False, "TenantAccessRevoked")],
            }, namespace)
            return
        request = {"serviceClass": service_class, "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
        if control.provider_service_spec(tenant, meta["name"], request) != spec.get("parameters"):
            raise PermissionError("Agent Rendering service parameters differ from the controller contract")
        service = kube.get("services", "comfyui-agent", "comfy-agent", "api/v1")
        if not (service.get("spec") or {}).get("clusterIP"):
            raise RuntimeError("Agent Rendering service endpoint is not ready")
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": "Ready", "reason": None,
            "access": {
                "endpointRef": "https://api.re8ch.com/rendering",
                "authentication": "oauth",
                "runtimeRef": "service://comfy-agent/comfyui-agent",
                "capabilitiesRef": "https://api.re8ch.com/rendering/v1/capabilities",
            },
            "humanCredentialRef": None,
            "conditions": [control.condition("Ready", True, "ExistingServiceEndpointReady")],
        }, namespace)
        return
    if service_class == "application.ledger.v1":
        if lifecycle in {"Suspended", "Deleting"}:
            phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
            kube.patch_status("tenantserviceinstances", meta["name"], {
                "observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None,
                "access": (instance.get("status") or {}).get("access"),
                "conditions": [control.condition("Ready", False, "TenantAccessRevoked")],
            }, namespace)
            return
        request = {"serviceClass": service_class, "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
        if control.provider_service_spec(tenant, meta["name"], request) != spec.get("parameters"):
            raise PermissionError("Ledger service parameters differ from the controller contract")
        service = kube.get("services", "ledger-api-gateway-local", "re8ch-ledger", "api/v1")
        if not (service.get("spec") or {}).get("clusterIP"):
            raise RuntimeError("Ledger service endpoint is not ready")
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": "Ready", "reason": None,
            "access": {"endpointRef": "https://cn.ledger.re8ch.com", "authentication": "oauth", "runtimeRef": "service://re8ch-ledger/ledger-api-gateway-local"},
            "humanCredentialRef": None,
            "conditions": [control.condition("Ready", True, "ExistingServiceEndpointReady")],
        }, namespace)
        return
    if service_class == "database.postgresql.shared.v1":
        # Tenant-created databases are reconciled by the independently released
        # provider. Existing authorities publish their official Supabase MCP
        # endpoints as ordinary Service Instances without coupling Catalog
        # registration to this execution adapter.
        adopted = {
            ("re8ch", "pg-re8ch"): ("supabase-pg-re8ch", "supabase-studio", "http://supabase-studio.supabase-pg-re8ch.svc.cluster.local:3000/api/mcp"),
            ("admin", "pg-identity"): ("supabase-identity", "supabase-identity-studio", "http://supabase-identity-studio.supabase-identity.svc.cluster.local:3000/api/mcp"),
            ("admin", "pg-billing"): ("supabase-billing", "supabase-billing-studio", "http://supabase-billing-studio.supabase-billing.svc.cluster.local:3000/api/mcp"),
        }
        target = adopted.get((tenant, meta["name"]))
        if not target:
            return
        if spec.get("parameters") or spec.get("plan") != "standard":
            raise PermissionError("PostgreSQL authority adoption is parameterless")
        if lifecycle in {"Suspended", "Deleting"}:
            phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
            kube.patch_status("tenantserviceinstances", meta["name"], {
                "observedGeneration": meta.get("generation", 1), "phase": phase,
                "access": (instance.get("status") or {}).get("access"),
                "conditions": [control.condition("Ready", False, "NativeMCPAccessRevoked")],
            }, namespace)
            return
        service_namespace, service_name, endpoint = target
        service = kube.get("services", service_name, service_namespace, "api/v1")
        if not (service.get("spec") or {}).get("clusterIP"):
            raise RuntimeError("Supabase Studio MCP service endpoint is not ready")
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": "Ready", "reason": None,
            "access": {"accessRef": f"capability://supabase-mcp/{tenant}/{meta['name']}",
                       "mcpRef": endpoint, "credentialMaterialReturned": False},
            "humanCredentialRef": None,
            "conditions": [control.condition("Ready", True, "NativeSupabaseMCPReady")],
        }, namespace)
        return
    if service_class == "ai.model-gateway.v1":
        request = {"serviceClass": service_class, "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
        if control.provider_service_spec(tenant, meta["name"], request) != spec.get("parameters"):
            raise PermissionError("Model gateway parameters differ from the controller contract")
        client = litellm_factory(kube)
        prior = instance.get("status") or {}
        if lifecycle in {"Suspended", "Deleting"}:
            revoke_litellm(kube, instance, client)
            phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
            kube.patch_status("tenantserviceinstances", meta["name"], {
                "observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None,
                "access": prior.get("access"), "humanCredentialRef": None,
                "conditions": [control.condition("Ready", False, "ProviderAccessRevoked")],
            }, namespace)
            return
        if lifecycle != "Requested":
            raise PermissionError("unsupported provider lifecycle")
        access = reconcile_litellm(kube, instance, client)
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": "Ready", "reason": None,
            "access": access, "humanCredentialRef": None,
            "conditions": [control.condition("Ready", True, "ProviderAccessReady")],
        }, namespace)
        return
    if service_class == "collaboration.stalwart.v1":
        request = {"serviceClass": service_class, "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
        if control.provider_service_spec(tenant, meta["name"], request) != spec.get("parameters"):
            raise PermissionError("Stalwart parameters differ from the controller contract")
        prior = instance.get("status") or {}
        if lifecycle in {"Suspended", "Deleting"}:
            revoke_stalwart_credential(kube, instance, stalwart_factory(kube))
            phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
            kube.patch_status("tenantserviceinstances", meta["name"], {
                "observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None,
                "access": prior.get("access"), "humanCredentialRef": None,
                "conditions": [control.condition("Ready", False, "TenantBindingRevokedMailboxRetained")],
            }, namespace)
            return
        if lifecycle != "Requested":
            raise PermissionError("unsupported provider lifecycle")
        identity = identity_factory()
        access = reconcile_stalwart(kube, instance, stalwart_factory(kube), identity)
        identity.record(instance, access, "AuthorizationRequired")
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": "AuthorizationRequired", "reason": None,
            "access": access, "humanCredentialRef": None,
            "conditions": [control.condition("Ready", False, "WorkloadBindingRequired")],
        }, namespace)
        return
    if service_class == "sandbox.runtime.v1":
        request = {"serviceClass": service_class, "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
        if control.provider_service_spec(tenant, meta["name"], request) != spec.get("parameters"):
            raise PermissionError("CubeSandbox parameters differ from the controller contract")
        prior = instance.get("status") or {}
        if lifecycle in {"Suspended", "Deleting"}:
            sandbox_id = str(((prior.get("access") or {}).get("providerSandboxId") or ""))
            if sandbox_id:
                client = cubesandbox_factory(kube)
                client.pause(sandbox_id) if lifecycle == "Suspended" else client.delete(sandbox_id)
            phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
            kube.patch_status("tenantserviceinstances", meta["name"], {
                "observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None,
                "access": unavailable_sandbox_access(instance), "humanCredentialRef": None,
                "observedAt": datetime.now(timezone.utc).isoformat(),
                "conditions": [control.condition("Ready", False, "RuntimeLeaseRevokedArtifactsRetained")],
            }, namespace)
            return
        if lifecycle != "Requested":
            raise PermissionError("unsupported provider lifecycle")
        def before_resume(key):
            admit_sandbox_resume(kube, instance, key)
        detail = cubesandbox_factory(kube).ensure(instance, before_resume=before_resume)
        digest = hashlib.sha256((tenant + "\n" + meta["uid"]).encode()).hexdigest()[:32]
        access = {"accessRef": f"capability://cubesandbox/{tenant}/{digest}",
                  "runtimeRef": "runtime://cubesandbox/cube-trial/v0.6.0",
                  "templateRef": "template://cubesandbox/tpl-0a3c5cfb6f2847b881b24668",
                  "providerSandboxId": detail["sandboxID"],
                  "providerState": detail["state"],
                  "consumable": True,
                  "publicIngress": False,
                  "imageDigest": spec["parameters"]["imageDigest"],
                  "ttlSeconds": spec["parameters"]["ttlSeconds"],
                  "networkClass": spec["parameters"]["networkClass"],
                  "retentionClass": spec["parameters"]["retentionClass"],
                  "credentialMaterialReturned": False}
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": "Ready", "reason": None,
            "access": access, "humanCredentialRef": None,
            "conditions": [control.condition("Ready", True, "CubeSandboxSessionReady")],
            "observedAt": datetime.now(timezone.utc).isoformat(),
            "resumeAttemptKey": (meta.get("annotations") or {}).get("tenancy.re8ch.com/last-operation-key") or prior.get("resumeAttemptKey"),
        }, namespace)
        return
    if service_class == "integration.github.enterprise-governance.v1":
        if tenant != "admin" or meta["name"] != "github-enterprise-governance":
            raise PermissionError("GitHub Enterprise Governance is an Admin-only singleton")
        request = {"serviceClass": service_class, "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
        if control.provider_service_spec(tenant, meta["name"], request) != spec.get("parameters"):
            raise PermissionError("GitHub Enterprise Governance parameters differ from the controller contract")
        phase = "Ready"
        reason = "GovernanceWorkflowBindingReady"
        if lifecycle in {"Suspended", "Deleting"}:
            phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
            reason = "GovernanceWorkflowBindingRevoked"
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None,
            "access": {
                "accessRef": "capability://github-enterprise-governance/admin/default",
                "appId": 5684168, "installationId": 180243962,
                "workflowRef": "re8ch/service-backend/.github/workflows/github-enterprise-governance-auth.yml@main",
                "credentialMaterialReturned": False,
            },
            "humanCredentialRef": None,
            "conditions": [control.condition("Ready", phase == "Ready", reason)],
        }, namespace)
        return
    if service_class == "infrastructure.ssh-broker.v1":
        if tenant != "admin" or meta["name"] != "ssh-broker":
            raise PermissionError("SSH broker is an Admin-only singleton")
        request = {"serviceClass": service_class, "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
        if control.provider_service_spec(tenant, meta["name"], request) != spec.get("parameters"):
            raise PermissionError("SSH broker parameters differ from the controller contract")
        phase = "Ready"
        reason = "SSHBrokerBindingReady"
        if lifecycle in {"Suspended", "Deleting"}:
            phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
            reason = "SSHBrokerBindingRevoked"
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None,
            "access": {
                "accessRef": "capability://ssh-broker/admin/default",
                "runtimeRef": "service://ai-operations/re8ch-ssh-broker",
                "credentialMaterialReturned": False,
            },
            "humanCredentialRef": None,
            "conditions": [control.condition("Ready", phase == "Ready", reason)],
        }, namespace)
        return
    if lifecycle in {"Suspended", "Deleting"}:
        prior = instance.get("status") or {}
        if service_class == "registry.harbor.v1" and shared_catalog_registry(kube, instance):
            return
        suspended_robots = revoke_harbor(kube, instance, harbor_factory(kube)) if service_class == "registry.harbor.v1" else None
        if service_class == "observability.grafana.v1":
            revoke_grafana(instance, grafana_factory(kube), kube=kube)
        phase = "Suspended" if lifecycle == "Suspended" else "Deleted"
        if spec.get("parameters", {}).get("identityUserRef"):
            try:
                identity_factory().record(instance, prior.get("access"), phase)
            except Exception:
                if service_class != "observability.grafana.v1":
                    raise
                LOG.warning("Could not record Grafana revocation in the identity store")
        status = {"observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None, "access": prior.get("access"), "humanCredentialRef": prior.get("humanCredentialRef"), "conditions": [control.condition("Ready", False, "ProviderAccessRevoked")]}
        if suspended_robots is not None:
            status["suspendedRobotIds"] = suspended_robots
            if (prior.get("access") or {}).get("robotCredentialRef"):
                status["access"] = {**prior["access"], "credentialVerified": False, "pullCredentialVerified": False}
        kube.patch_status("tenantserviceinstances", meta["name"], status, namespace)
        return
    if lifecycle != "Requested":
        raise PermissionError("unsupported provider lifecycle")
    request = {"serviceClass": service_class, "planRef": spec["plan"], "parameters": spec.get("parameters") or {}}
    normalized = control.provider_service_spec(tenant, meta["name"], request)
    if normalized != spec.get("parameters"):
        raise PermissionError("provider service parameters differ from the controller contract")
    subject = spec.get("parameters", {}).get("identityUserRef")
    if service_class == "registry.harbor.v1" and not subject:
        if shared_catalog_registry(kube, instance):
            return
        client = harbor_factory(kube)
        access = reconcile_harbor_robot(kube, instance, client)
        pending_restore = []
        if spec["plan"] == "build-push":
            # A failed pull probe must neither downgrade the builder nor authorize its use by kubelet.
            try:
                pull = reconcile_harbor_robot(kube, instance, client, workload_pull=True)
                if meta["name"] == tenant + "-build" and pull["credentialVerified"]:
                    project_catalog_pull(kube, instance, pull)
                    access.update(pullSecretName="catalog-registry-pull", pullSecretNamespace=namespace)
            except Exception as exc:
                LOG.warning("Workload pull robot unavailable for %s/%s (%s)", namespace, meta["name"], type(exc).__name__)
                access["pullCredentialVerified"] = False
                prior = instance.get("status") or {}
                pull_id = (prior.get("access") or {}).get("pullRobotId")
                if pull_id in (prior.get("suspendedRobotIds") or []):
                    pending_restore = [pull_id]
            else:
                access["pullCredentialVerified"] = pull["credentialVerified"]
                if pull["credentialVerified"]:
                    access.update(pullRobotId=pull["robotId"], pullRobotCredentialRef=pull["robotCredentialRef"])
        kube.patch_status("tenantserviceinstances", meta["name"], {
            "observedGeneration": meta.get("generation", 1), "phase": "Ready", "reason": None,
            "access": access, "conditions": [control.condition("Ready", True, "ProviderAccessReady")],
            "suspendedRobotIds": pending_restore, "humanCredentialRef": None,
        }, namespace)
        return
    try:
        identity = identity_factory()
        identity_email = identity.human_email(tenant, subject)
    except PermissionError:
        prior = instance.get("status") or {}
        if not prior.get("access") and service_class != "observability.grafana.v1":
            raise
        if service_class == "registry.harbor.v1" and shared_catalog_registry(kube, instance):
            return
        suspended_robots = revoke_harbor(kube, instance, harbor_factory(kube)) if service_class == "registry.harbor.v1" else None
        if service_class == "observability.grafana.v1":
            revoke_grafana(instance, grafana_factory(kube), kube=kube)
        status = {
            "observedGeneration": meta.get("generation", 1),
            "phase": "Suspended", "reason": "IdentityMembershipRevoked",
            "access": prior.get("access"), "humanCredentialRef": prior.get("humanCredentialRef"),
            "conditions": [control.condition("Ready", False, "IdentityMembershipRevoked")],
        }
        if suspended_robots is not None:
            status["suspendedRobotIds"] = suspended_robots
            if (prior.get("access") or {}).get("robotCredentialRef"):
                status["access"] = {**prior["access"], "credentialVerified": False, "pullCredentialVerified": False}
        kube.patch_status("tenantserviceinstances", meta["name"], status, namespace)
        return
    except Exception:
        if service_class == "observability.grafana.v1":
            revoke_grafana(instance, grafana_factory(kube), kube=kube)
        raise
    access = reconcile_harbor(kube, instance, harbor_factory(kube), identity_email) if service_class == "registry.harbor.v1" else reconcile_grafana(kube, instance, grafana_factory(kube), identity_email)
    identity.record(instance, access, "Ready")
    status = {"observedGeneration": meta.get("generation", 1), "phase": "Ready", "reason": None, "access": access, "humanCredentialRef": access.get("humanCredentialRef"), "conditions": [control.condition("Ready", True, "ProviderAccessReady")]}
    if service_class == "registry.harbor.v1":
        status["suspendedRobotIds"] = []
    kube.patch_status("tenantserviceinstances", meta["name"], status, namespace)


def run_once(kube) -> None:
    for instance in kube.list("tenantserviceinstances"):
        if instance.get("spec", {}).get("serviceClass") not in control.PROVIDER_SERVICE_CLASSES:
            continue
        try:
            reconcile_instance(kube, instance)
        except Exception as exc:
            if isinstance(exc, HarborError):
                LOG.error("Harbor provider HTTP %s for %s/%s", exc.status,
                          instance["metadata"]["namespace"], instance["metadata"]["name"])
            else:
                LOG.exception("provider reconcile failed for %s/%s", instance.get("metadata", {}).get("namespace"), instance.get("metadata", {}).get("name"))
            meta = instance["metadata"]
            status = {"observedGeneration": meta.get("generation", 1), "phase": "Failed", "reason": str(exc)[:256], "conditions": [control.condition("Ready", False, "ProviderReconcileFailed")]}
            if instance["spec"]["serviceClass"] == "registry.harbor.v1":
                if isinstance(exc, HarborError):
                    status["reason"] = f"Harbor provider HTTP {exc.status}"
                if ((instance.get("status") or {}).get("access") or {}).get("robotCredentialRef"):
                    status["access"] = {"credentialVerified": False, "pullCredentialVerified": False}
            if instance["spec"]["serviceClass"] == "sandbox.runtime.v1":
                status.update(access=unavailable_sandbox_access(instance),
                              observedAt=datetime.now(timezone.utc).isoformat())
            kube.patch_status("tenantserviceinstances", meta["name"], status, meta["namespace"])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    client = control.Kubernetes()
    while True:
        try:
            run_once(client)
        except Exception:
            LOG.exception("provider scan failed")
        time.sleep(15)
