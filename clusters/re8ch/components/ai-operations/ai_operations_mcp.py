#!/usr/bin/env python3
"""RE8CH three-plane MCP server with Dex activation and permanent device tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shlex
import ssl
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from harbor_integration import HarborClient, HarborError, KubernetesCredentialStore, RedemptionRegistry, desired_tenant
from harbor_supply_chain import SupplyChainClient
from github_source_credentials import (
    GitHubSourceCredentialStore,
    GitHubSourceIssuer,
    SourceCredentialAudit,
)
from tenant_infrastructure import ServiceError, ServiceStore, catalog as service_catalog
from grafana_exploration import (
    RESULTS as GRAFANA_RESULTS,
    ExplorationError,
    GrafanaClient as TenantGrafanaClient,
    analyze_series,
    datasource_capability,
    execute_query as execute_grafana_query,
    frames_to_series,
    grafana_capabilities,
    grafana_capability,
    indicators as calculate_grafana_indicators,
    lag_correlations,
    stable_hash,
    tenant_config as grafana_tenant_config,
)

PROFILE = os.getenv("RE8CH_TOOL_PROFILE", "cloud").lower()
AUDIENCE = os.getenv("RE8CH_TOOL_AUDIENCE", f"re8ch-{PROFILE}-tool")
LISTEN_HOST = os.getenv("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.getenv("LISTEN_PORT", "19443"))
DEX_USERINFO_URL = os.getenv("DEX_USERINFO_URL", "https://auth.re8ch.com/userinfo")
SUPABASE_ISSUER = "https://db-rw.re8ch.com/auth/v1"
SUPABASE_USER_URL = os.getenv("SUPABASE_USER_URL", "http://supabase-identity-auth.supabase-identity.svc:9999/user")
REGISTRY_PATH = Path(os.getenv("DEVICE_REGISTRY_PATH", "/var/lib/re8ch-ai-operations/devices.db"))
NODE_INVENTORY_PATH = Path(os.getenv("NODE_INVENTORY_PATH", "/etc/re8ch-ai-operations/nodes.json"))
KUBECONFIG_DIR = Path(os.getenv("KUBECONFIG_DIR", "/etc/re8ch-ai-operations/kubeconfigs"))
SSH_CONFIG = os.getenv("SSH_CONFIG", "/etc/re8ch-ai-operations/ssh_config")
SSH_IDENTITY_FILE = os.getenv("SSH_IDENTITY_FILE", "/etc/re8ch-ai-operations/id_ed25519")
BYOC_KNOWN_HOSTS = os.getenv("BYOC_KNOWN_HOSTS", "/etc/re8ch-ai-operations/byoc_known_hosts")
MAX_TIMEOUT = int(os.getenv("MAX_COMMAND_TIMEOUT_SECONDS", "3600"))
MAX_OUTPUT = int(os.getenv("MAX_OUTPUT_BYTES", str(4 * 1024 * 1024)))
ADMIN_GROUP = os.getenv("ADMIN_GROUP", "re8ch:k8s-admins")
SERVICE_API_TOKEN = os.getenv("SERVICE_API_TOKEN", "")
VMCP_TOKEN_EXCHANGE_TTL = int(os.getenv("VMCP_TOKEN_EXCHANGE_TTL_SECONDS", "300"))
HARBOR_URL = os.getenv("HARBOR_URL", "https://registry.re8ch.com")
GRAFANA_URL = os.getenv("GRAFANA_URL", "https://grafana.service.re8ch.com/grafana")
HARBOR_TENANTS_PATH = Path(os.getenv("HARBOR_TENANTS_PATH", "/etc/re8ch-ai-operations/harbor-tenants.json"))
GITHUB_SOURCE_POLICY_PATH = Path(os.getenv("GITHUB_SOURCE_POLICY_PATH", "/etc/re8ch-ai-operations/github-source-policy.json"))
CREDENTIAL_NAMESPACE = os.getenv("CREDENTIAL_NAMESPACE", "credential-broker")
TENANT_SERVICE_DB = Path(os.getenv("TENANT_SERVICE_DB", "/var/lib/re8ch-ai-operations/tenant-services.db"))
BYOC_AGENT_CHART = os.getenv("BYOC_AGENT_CHART", "oci://ghcr.io/re8ch/charts/among-clusters-agent")
BYOC_AGENT_CHART_DIGEST = os.getenv("BYOC_AGENT_CHART_DIGEST", "sha256:e546d8e9056a85b813488524282727a6135a0cc544f39d2dc5a8afe23bb042a3")
BYOC_AGENT_IMAGE = os.getenv("BYOC_AGENT_IMAGE", "ghcr.io/re8ch/among-clusters@sha256:36065d8d2335e0a447d24a0b07562c859b54cee1cfb1e824e536addfe2d6557a")
BYOC_AGENT_CHART_IDENTITY = os.getenv("BYOC_AGENT_CHART_IDENTITY", "https://github.com/re8ch/among-clusters/.github/workflows/release.yaml@refs/tags/v0.3.25")
SUPPLY_CHAIN_URL = os.getenv("HARBOR_SUPPLY_CHAIN_URL", "http://harbor-supply-chain.tenant-infrastructure.svc")
DYNAMIC_SKILL_ADMIN_URL = os.getenv("DYNAMIC_SKILL_ADMIN_URL", "")
SUPPLY_CHAIN_REQUIRED = os.getenv("HARBOR_SUPPLY_CHAIN_REQUIRED", "false").lower() == "true"
TENANT_CONTROL_URL = os.getenv("TENANT_CONTROL_URL", "").rstrip("/")
AUTH_DISCOVERY_URL = os.getenv(
    "AUTH_DISCOVERY_URL",
    "https://auth.re8ch.com/.well-known/openid-configuration",
)
ARTCHAIS_TENANT_REF = os.getenv("ARTCHAIS_TENANT_REF", "artchais")
TENANT_CLAIM_SERVICE_TOKEN = os.getenv("TENANT_CLAIM_SERVICE_TOKEN", "")
TENANT_USAGE_CLIENT = os.getenv("TENANT_USAGE_CLIENT", "")
TENANT_USAGE_AUDIENCE = "re8ch-usage"


def authenticated_usage_collector(authorization: str) -> bool:
    """Verify a projected Birfucate service account token with Kubernetes."""
    if not TENANT_USAGE_CLIENT or not authorization.startswith("Bearer "):
        return False
    token = authorization[7:]
    if not token or len(token) > 16384:
        return False
    host = os.getenv("KUBERNETES_SERVICE_HOST", "")
    if not host:
        return False
    service_token = Path("/var/run/secrets/kubernetes.io/serviceaccount/token").read_text().strip()
    ca = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
    request = urllib.request.Request(
        f"https://{host}:{os.getenv('KUBERNETES_SERVICE_PORT', '443')}/apis/authentication.k8s.io/v1/tokenreviews",
        data=json.dumps({"apiVersion": "authentication.k8s.io/v1", "kind": "TokenReview", "spec": {"token": token, "audiences": [TENANT_USAGE_AUDIENCE]}}).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + service_token}, method="POST",
    )
    with urllib.request.urlopen(request, timeout=3, context=ssl.create_default_context(cafile=ca)) as response:
        status = json.load(response).get("status", {})
    return bool(status.get("authenticated") and status.get("user", {}).get("username") == TENANT_USAGE_CLIENT and TENANT_USAGE_AUDIENCE in status.get("audiences", []))

PROFILE_GROUPS = {
    "cloud": {ADMIN_GROUP},
    "infra": {ADMIN_GROUP, "re8ch:infra-operators"},
    "orchestra": {ADMIN_GROUP, "re8ch:agent-operators"},
    "all": {ADMIN_GROUP, "re8ch:infra-operators", "re8ch:agent-operators"},
    "admin": {"re8ch:tenant-admins"},
    "tenant": set(),
}
ALLOW_AUTHENTICATED_DEX = os.getenv("ALLOW_AUTHENTICATED_DEX", "false").lower() == "true"

OPERATIONS: dict[str, dict[str, Any]] = {}
SESSIONS: dict[str, subprocess.Popen[bytes]] = {}
SESSION_LOCK = threading.Lock()
SOURCE_CREDENTIAL_LOCK = threading.Lock()
INSTALL_STATES: dict[str, tuple[str, int, str]] = {}
INSTALL_STATE_LOCK = threading.Lock()
DEX_AUTH_URL = os.getenv("DEX_AUTH_URL", "https://auth.re8ch.com/authorize")
DEX_TOKEN_URL = os.getenv("DEX_TOKEN_URL", "https://auth.re8ch.com/token")
INSTALL_CLIENT_ID = os.getenv("INSTALL_CLIENT_ID", "re8ch-marketplace-installer")
INSTALL_REDIRECT_URI = os.getenv("INSTALL_REDIRECT_URI", "https://marketplace.re8ch.com/install/callback")
INSTALL_STATE_HMAC_KEY = os.getenv("INSTALL_STATE_HMAC_KEY", "")
MARKETPLACE_SOURCE = os.getenv("MARKETPLACE_SOURCE", "https://github.com/re8ch-ai/codex-admin-plugins.git")
CAPSULE_SIGNING_KEY = os.getenv("CAPSULE_SIGNING_KEY", "")
CAPSULE_POLICY_REVISION = int(os.getenv("CAPSULE_POLICY_REVISION", "1"))
CAPSULE_POLICY_PATH = Path(os.getenv("CAPSULE_POLICY_PATH", "/etc/re8ch-ai-operations/capsule-policy.json"))
CAPSULE_MAX_FILES_BYTES = int(os.getenv("CAPSULE_MAX_FILES_BYTES", str(8 * 1024 * 1024)))

CREDENTIAL_CATALOG = {
    "node-ssh": {"kind": "file", "paths": [SSH_CONFIG, SSH_IDENTITY_FILE], "actions": ["shell", "file"]},
    "kubernetes": {"kind": "file", "paths": [str(KUBECONFIG_DIR / "re8ch.yaml")], "actions": ["kubectl"]},
    "harbor-api": {"kind": "environment", "env": "HARBOR_ADMIN_PASSWORD", "actions": ["harbor-api"]},
    "grafana-api": {"kind": "kubernetes-secret", "namespace": "qianwen-ops", "name": "panel-grafana-admin-recovery", "keys": ["username", "password"], "actions": ["grafana-api"]},
    "litellm-api": {"kind": "environment", "env": "LITELLM_API_TOKEN", "actions": ["litellm-read"]},
    "github-native": {"kind": "environment", "env": "GH_TOKEN", "actions": ["github-api"]},
}


def now() -> int:
    return int(time.time())


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def signed_install_state(nonce: str, issued_at: int) -> str:
    payload = f"{nonce}.{issued_at}"
    signature = hmac.new(INSTALL_STATE_HMAC_KEY.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{b64url(signature)}"


def verify_install_state(value: str) -> str | None:
    try:
        nonce, issued, _ = value.split(".", 2)
        issued_at = int(issued)
    except (ValueError, TypeError):
        return None
    if abs(now() - issued_at) > 600:
        return None
    return nonce if hmac.compare_digest(value, signed_install_state(nonce, issued_at)) else None


class DeviceRegistry:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.lock = threading.Lock()
        with self.connect() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS devices (
                  device_id TEXT PRIMARY KEY,
                  dex_subject TEXT NOT NULL,
                  groups_json TEXT NOT NULL,
                  audience TEXT NOT NULL,
                  token_hash TEXT NOT NULL UNIQUE,
                  public_key TEXT,
                  created_at INTEGER NOT NULL,
                  last_used_at INTEGER,
                  enabled INTEGER NOT NULL DEFAULT 1,
                  deactivated_at INTEGER,
                  revision INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS registry_meta (
                  id INTEGER PRIMARY KEY CHECK (id = 1),
                  revision INTEGER NOT NULL
                );
                INSERT OR IGNORE INTO registry_meta(id, revision) VALUES (1, 0);
                CREATE TABLE IF NOT EXISTS capsules (
                  capsule_id TEXT PRIMARY KEY,
                  payload_json TEXT NOT NULL,
                  signature TEXT NOT NULL,
                  subject TEXT NOT NULL,
                  status TEXT NOT NULL,
                  created_at INTEGER NOT NULL,
                  executed_at INTEGER,
                  operation_id TEXT,
                  result_json TEXT
                );
                """
            )

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def activate(self, subject: str, groups: list[str], public_key: str | None) -> tuple[dict[str, Any], str]:
        token = "r8d_" + secrets.token_urlsafe(48)
        device_id = "dev_" + uuid.uuid4().hex
        with self.lock, self.connect() as db:
            revision = db.execute("UPDATE registry_meta SET revision=revision+1 WHERE id=1 RETURNING revision").fetchone()[0]
            created = now()
            db.execute(
                "INSERT INTO devices VALUES (?,?,?,?,?,?,?,?,1,NULL,?)",
                (device_id, subject, json.dumps(sorted(set(groups))), AUDIENCE, token_hash(token), public_key, created, None, revision),
            )
            db.commit()
        return {"device_id": device_id, "audience": AUDIENCE, "created_at": created, "enabled": True, "revision": revision}, token

    def authenticate(self, token: str) -> dict[str, Any] | None:
        if not token.startswith("r8d_"):
            return None
        digest = token_hash(token)
        with self.lock, self.connect() as db:
            row = db.execute(
                "SELECT * FROM devices WHERE token_hash=? AND audience=? AND enabled=1", (digest, AUDIENCE)
            ).fetchone()
            if row is None:
                return None
            db.execute("UPDATE devices SET last_used_at=? WHERE device_id=?", (now(), row["device_id"]))
            db.commit()
        return {"subject": row["dex_subject"], "groups": json.loads(row["groups_json"]), "device_id": row["device_id"], "auth_type": "device"}

    def deactivate(self, device_id: str, actor: str) -> dict[str, Any]:
        with self.lock, self.connect() as db:
            revision = db.execute("UPDATE registry_meta SET revision=revision+1 WHERE id=1 RETURNING revision").fetchone()[0]
            changed = db.execute(
                "UPDATE devices SET enabled=0,deactivated_at=?,revision=? WHERE device_id=? AND enabled=1",
                (now(), revision, device_id),
            ).rowcount
            db.commit()
        return {"device_id": device_id, "deactivated": bool(changed), "revision": revision, "actor": actor}

    def status(self, device_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT device_id,dex_subject,audience,created_at,last_used_at,enabled,deactivated_at,revision FROM devices WHERE device_id=?",
                (device_id,),
            ).fetchone()
        return dict(row) if row else None

    def store_capsule(self, payload: dict[str, Any], signature: str, subject: str) -> None:
        with self.lock, self.connect() as db:
            db.execute(
                "INSERT INTO capsules(capsule_id,payload_json,signature,subject,status,created_at) VALUES (?,?,?,?,?,?)",
                (payload["capsule_id"], canonical_json(payload), signature, subject, "signed", payload["created_at"]),
            )
            db.commit()

    def consume_capsule(self, capsule_id: str, subject: str) -> dict[str, Any] | None:
        with self.lock, self.connect() as db:
            row = db.execute("SELECT * FROM capsules WHERE capsule_id=? AND subject=?", (capsule_id, subject)).fetchone()
            if row is None or row["status"] != "signed":
                return None
            changed = db.execute(
                "UPDATE capsules SET status='running',executed_at=? WHERE capsule_id=? AND status='signed'",
                (now(), capsule_id),
            ).rowcount
            db.commit()
        return dict(row) if changed else None

    def finish_capsule(self, capsule_id: str, result: dict[str, Any]) -> None:
        status = "succeeded" if result.get("exit_code") == 0 else "failed"
        with self.lock, self.connect() as db:
            db.execute(
                "UPDATE capsules SET status=?,operation_id=?,result_json=? WHERE capsule_id=?",
                (status, result.get("operation_id"), canonical_json(result), capsule_id),
            )
            db.commit()

    def capsule_status(self, capsule_id: str, subject: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT capsule_id,status,created_at,executed_at,operation_id FROM capsules WHERE capsule_id=? AND subject=?",
                (capsule_id, subject),
            ).fetchone()
        return dict(row) if row else None


REGISTRY: DeviceRegistry | None = None


def registry() -> DeviceRegistry:
    global REGISTRY
    if REGISTRY is None:
        REGISTRY = DeviceRegistry(REGISTRY_PATH)
    return REGISTRY


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def capsule_signature(payload: dict[str, Any]) -> str:
    if not CAPSULE_SIGNING_KEY:
        raise RuntimeError("capsule signing key is not configured")
    digest = hmac.new(CAPSULE_SIGNING_KEY.encode(), canonical_json(payload).encode(), hashlib.sha256).digest()
    return b64url(digest)


def capsule_policy() -> dict[str, Any]:
    if not CAPSULE_POLICY_PATH.exists():
        return {"revision": CAPSULE_POLICY_REVISION, "rules": []}
    value = json.loads(CAPSULE_POLICY_PATH.read_text())
    if not isinstance(value.get("rules"), list):
        raise ValueError("capsule policy rules must be a list")
    return value


def authorize_capsule(identity: dict[str, Any], action: str, node: str, credential_refs: list[str]) -> dict[str, Any]:
    if identity.get("auth_type") != "device" or not identity.get("subject") or not identity.get("device_id"):
        raise PermissionError("registered device identity is required")
    if ADMIN_GROUP not in set(identity.get("groups") or []):
        raise PermissionError("node operations require the platform administrator group")
    if action in {"shell", "file"} and "node-ssh" not in credential_refs:
        raise PermissionError("node-ssh credential reference is required")
    target = resolve_node(node)
    policy = capsule_policy()
    groups = set(identity.get("groups") or [])
    for rule in policy["rules"]:
        required_groups = set(rule.get("groups") or [])
        if action not in rule.get("actions", []):
            continue
        if "*" not in rule.get("nodes", []) and target["id"] not in rule.get("nodes", []):
            continue
        if required_groups and not groups.intersection(required_groups):
            continue
        if not set(credential_refs).issubset(set(rule.get("credential_refs", []))):
            continue
        return {"policy_revision": int(policy.get("revision", CAPSULE_POLICY_REVISION)), "rule": rule["name"], "node": target["id"], "action": action, "authorized": True}
    raise PermissionError("authorization policy denied capsule")


class CredentialBroker:
    """Resolve credential references for runners without exposing credential material."""

    def resolve(self, refs: list[str], action: str) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        for ref in refs:
            item = CREDENTIAL_CATALOG.get(ref)
            if not item or action not in item.get("actions", []):
                raise PermissionError(f"credential reference is not allowed for {action}")
            if item["kind"] == "file":
                if not all(Path(path).exists() for path in item["paths"]):
                    raise RuntimeError(f"credential reference is unavailable: {ref}")
                resolved[ref] = {"kind": "file", "paths": list(item["paths"])}
            elif item["kind"] == "environment":
                value = os.getenv(item["env"])
                if not value:
                    raise RuntimeError(f"credential reference is unavailable: {ref}")
                resolved[ref] = {"kind": "environment", "value": value}
            else:
                resolved[ref] = {"kind": item["kind"]}
        return resolved


class NodeRunner:
    def run(self, capsule: dict[str, Any], credentials: dict[str, Any]) -> dict[str, Any]:
        # Capsule commands may use broker-held credentials. Never capture their
        # output (or argv) in MCP responses, operation history, or SQLite.
        if capsule["action"] not in {"shell", "file"}:
            raise ValueError("node runner supports shell and file capsules")
        ssh_credential = credentials.get("node-ssh")
        if ssh_credential != {"kind": "file", "paths": [SSH_CONFIG, SSH_IDENTITY_FILE]}:
            raise PermissionError("node-ssh credential is unavailable or unbound")
        node = resolve_node(capsule["node"])
        for item in capsule.get("files") or []:
            path = item["remote_path"]
            if not path.startswith("/var/tmp/re8ch-capsules/") or ".." in Path(path).parts:
                raise ValueError("capsule files must target /var/tmp/re8ch-capsules")
            data = base64.b64decode(item["data_base64"], validate=True)
            upload = f"install -d -m 700 {shlex.quote(str(Path(path).parent))} && base64 -d > {shlex.quote(path)}"
            result = command_result(capsule_ssh_argv(node, upload), base64.b64encode(data).decode(), 300, capture_output=False)
            if result["exit_code"] != 0:
                return result
        return command_result(capsule_ssh_argv(node, capsule.get("command") or "true"), None, MAX_TIMEOUT, capture_output=False)


def credential_catalog() -> list[dict[str, Any]]:
    values = []
    for name, item in CREDENTIAL_CATALOG.items():
        available = True
        if item["kind"] == "file":
            available = all(Path(path).exists() for path in item["paths"])
        elif item["kind"] == "environment":
            available = bool(os.getenv(item["env"]))
        elif item["kind"] == "kubernetes-secret":
            command = ["kubectl", "--kubeconfig", str(KUBECONFIG_DIR / "re8ch.yaml"), "--namespace", item["namespace"], "get", "secret", item["name"]]
            available = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False).returncode == 0
        values.append({"name": name, "kind": item["kind"], "actions": item["actions"], "available": available})
    return values


def create_capsule(identity: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    refs = sorted(set(args.get("credential_refs") or []))
    policy = authorize_capsule(identity, args["action"], args["node"], refs)
    files = args.get("files") or []
    total = sum(len(base64.b64decode(item["data_base64"], validate=True)) for item in files)
    if total > CAPSULE_MAX_FILES_BYTES:
        raise ValueError("capsule files exceed maximum size")
    payload = {
        "version": 1,
        "capsule_id": "cap_" + uuid.uuid4().hex,
        "nonce": secrets.token_urlsafe(24),
        "created_at": now(),
        "subject": identity["subject"],
        "device_id": identity.get("device_id"),
        "policy_revision": policy["policy_revision"],
        "node": policy["node"],
        "action": args["action"],
        "command": args.get("command", ""),
        "credential_refs": refs,
        "files": files,
    }
    signature = capsule_signature(payload)
    registry().store_capsule(payload, signature, identity["subject"])
    return {"capsule": payload, "signature": signature, "status": "signed", "replay": "one-time"}


def execute_capsule(identity: dict[str, Any], capsule: dict[str, Any], signature: str) -> dict[str, Any]:
    if capsule.get("subject") != identity.get("subject"):
        raise PermissionError("capsule identity mismatch")
    if not identity.get("device_id") or capsule.get("device_id") != identity.get("device_id"):
        raise PermissionError("capsule device identity mismatch")
    if not hmac.compare_digest(signature, capsule_signature(capsule)):
        raise PermissionError("capsule signature is invalid")
    decision = authorize_capsule(identity, capsule["action"], capsule["node"], capsule.get("credential_refs") or [])
    if capsule.get("policy_revision") != decision["policy_revision"]:
        raise PermissionError("capsule policy revision is no longer current")
    credentials = CredentialBroker().resolve(capsule.get("credential_refs") or [], capsule["action"])
    saved = registry().consume_capsule(capsule["capsule_id"], identity["subject"])
    if not saved:
        raise PermissionError("capsule is unknown or already consumed")
    result = NodeRunner().run(capsule, credentials)
    registry().finish_capsule(capsule["capsule_id"], result)
    return {"capsule_id": capsule["capsule_id"], "runner": "ssh-node-runner", "policy_revision": capsule["policy_revision"], "policy_rule": decision["rule"], "credential_refs": sorted(credentials), "credential_material_exposed": False, **result}


def dex_identity(token: str) -> dict[str, Any] | None:
    try:
        encoded = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        token_audience = claims.get("aud", [])
        audiences = {token_audience} if isinstance(token_audience, str) else set(token_audience)
    except Exception:
        return None
    if AUDIENCE not in audiences:
        return None
    request = urllib.request.Request(DEX_USERINFO_URL, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.load(response)
    except (urllib.error.URLError, ValueError):
        return None
    subject = data.get("sub")
    groups = data.get("groups") or []
    if not subject or not isinstance(groups, list):
        return None
    tenant = data.get("tenant") or data.get("tenantRef")
    return {
        "subject": subject,
        "issuer": "https://auth.re8ch.com",
        "email": data.get("email"),
        "email_verified": data.get("email_verified") is True,
        "groups": groups,
        "tenant": tenant,
        "auth_type": "dex",
    }


def supabase_identity(token: str) -> dict[str, Any] | None:
    """Validate a GoTrue token with GoTrue before trusting its subject."""
    if len(token) > 16384:
        return None
    try:
        encoded = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        if claims.get("iss") != SUPABASE_ISSUER or claims.get("aud") != "authenticated":
            return None
        request = urllib.request.Request(SUPABASE_USER_URL, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=5) as response:
            user = json.load(response)
    except (IndexError, ValueError, TypeError, urllib.error.URLError):
        return None
    subject = str(user.get("id") or "") if isinstance(user, dict) else ""
    if not subject or subject != claims.get("sub") or user.get("is_anonymous") is True:
        return None
    return {"subject": subject, "issuer": SUPABASE_ISSUER, "email": user.get("email"),
            "groups": [], "auth_type": "supabase", "_supabase_access_token": token}


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def mint_vmcp_identity_token(identity: dict[str, Any]) -> tuple[str, int]:
    if not SERVICE_API_TOKEN:
        raise RuntimeError("vMCP identity exchange is not configured")
    issued_at = int(time.time())
    expires_in = max(30, min(VMCP_TOKEN_EXCHANGE_TTL, 600))
    payload = {
        "iss": "re8ch-vmcp-token-exchange",
        "aud": AUDIENCE,
        "sub": str(identity.get("subject") or ""),
        "upstream_iss": str(identity.get("issuer") or "https://auth.re8ch.com"),
        "groups": sorted({str(group) for group in identity.get("groups") or []}),
        "iat": issued_at,
        "exp": issued_at + expires_in,
    }
    if not payload["sub"]:
        raise PermissionError("subject token has no identity")
    encoded = _b64url_encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    signature = hmac.new(SERVICE_API_TOKEN.encode(), encoded.encode(), hashlib.sha256).digest()
    return f"r8x_{encoded}.{_b64url_encode(signature)}", expires_in


def vmcp_exchange_identity(token: str) -> dict[str, Any] | None:
    if not SERVICE_API_TOKEN or not token.startswith("r8x_"):
        return None
    try:
        encoded, supplied_signature = token[4:].split(".", 1)
        expected_signature = hmac.new(
            SERVICE_API_TOKEN.encode(), encoded.encode(), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(_b64url_decode(supplied_signature), expected_signature):
            return None
        payload = json.loads(_b64url_decode(encoded))
        now_epoch = int(time.time())
        if (
            payload.get("iss") != "re8ch-vmcp-token-exchange"
            or payload.get("aud") != AUDIENCE
            or not payload.get("sub")
            or int(payload.get("iat", 0)) > now_epoch + 30
            or int(payload.get("exp", 0)) <= now_epoch
        ):
            return None
        groups = payload.get("groups") or []
        if not isinstance(groups, list) or any(not isinstance(group, str) for group in groups):
            return None
        return {
            "subject": payload["sub"],
            "issuer": payload.get("upstream_iss") or "https://auth.re8ch.com",
            "groups": groups,
            "auth_type": "dex",
        }
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def exchange_vmcp_subject_token(form: dict[str, list[str]]) -> dict[str, Any]:
    expected_grant = "urn:ietf:params:oauth:grant-type:token-exchange"
    access_token_type = "urn:ietf:params:oauth:token-type:access_token"
    if (form.get("grant_type") or [""])[0] != expected_grant:
        raise ValueError("unsupported_grant_type")
    if (form.get("subject_token_type") or [access_token_type])[0] != access_token_type:
        raise ValueError("unsupported_subject_token_type")
    if (form.get("audience") or [""])[0] != AUDIENCE:
        raise PermissionError("invalid_target")
    subject_token = (form.get("subject_token") or [""])[0]
    identity = supabase_identity(subject_token) if PROFILE == "tenant" else dex_identity(subject_token)
    if not identity:
        raise PermissionError("invalid_subject_token")
    if PROFILE == "tenant":
        # Preserve the user JWT so PostgREST can apply that user's RLS on every
        # tenant operation. The backend validates it again with GoTrue.
        return {
            "access_token": subject_token,
            "issued_token_type": access_token_type,
            "token_type": "Bearer",
            "expires_in": max(1, min(int(json.loads(_b64url_decode(subject_token.split(".")[1]))["exp"]) - int(time.time()), 600)),
        }
    access_token, expires_in = mint_vmcp_identity_token(identity)
    return {
        "access_token": access_token,
        "issued_token_type": access_token_type,
        "token_type": "Bearer",
        "expires_in": expires_in,
    }


def allowed(identity: dict[str, Any]) -> bool:
    if identity.get("auth_type") == "service" and identity.get("subject"):
        return True
    if PROFILE == "admin":
        return "re8ch:tenant-admins" in set(identity.get("groups", []))
    if PROFILE == "tenant" and identity.get("auth_type") == "supabase" and identity.get("subject"):
        return True
    if ALLOW_AUTHENTICATED_DEX and identity.get("auth_type") in {"dex", "device"} and identity.get("subject"):
        return True
    return bool(set(identity.get("groups", [])) & PROFILE_GROUPS.get(PROFILE, set()))


def command_result(argv: list[str], stdin: str | None, timeout: int, *, capture_output: bool = True) -> dict[str, Any]:
    operation_id = "op_" + uuid.uuid4().hex
    started = now()
    timeout = max(1, min(timeout, MAX_TIMEOUT))
    try:
        proc = subprocess.run(
            argv,
            input=stdin.encode() if stdin is not None else None,
            stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
            stderr=subprocess.PIPE if capture_output else subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        result = {
            "operation_id": operation_id,
            "exit_code": proc.returncode,
            "started_at": started,
            "finished_at": now(),
        }
        if capture_output:
            result.update({"argv": argv, "stdout": proc.stdout[:MAX_OUTPUT].decode(errors="replace"),
                           "stderr": proc.stderr[:MAX_OUTPUT].decode(errors="replace"),
                           "truncated": len(proc.stdout) > MAX_OUTPUT or len(proc.stderr) > MAX_OUTPUT})
        else:
            result["output_suppressed"] = True
    except subprocess.TimeoutExpired as exc:
        result = {
            "operation_id": operation_id,
            "exit_code": 124,
            "started_at": started,
            "finished_at": now(),
        }
        if capture_output:
            result.update({"argv": argv, "stdout": (exc.stdout or b"")[:MAX_OUTPUT].decode(errors="replace"),
                           "stderr": "command timed out", "truncated": False})
        else:
            result["output_suppressed"] = True
    OPERATIONS[operation_id] = result
    return result


def inventory() -> list[dict[str, Any]]:
    return json.loads(NODE_INVENTORY_PATH.read_text()) if NODE_INVENTORY_PATH.exists() else []


def resolve_node(node: str) -> dict[str, Any]:
    for entry in inventory():
        if entry.get("id") == node and entry.get("enabled", True):
            return entry
    raise ValueError("unknown or disabled node")


def resolve_byoc_endpoint(ssh_ref: str, tenant_ref: str) -> dict[str, Any]:
    endpoint = resolve_node(ssh_ref)
    byoc = endpoint.get("byoc") or {}
    required = {"tenantRef", "hostFingerprint", "clusterUID", "clusterID", "regionRef"}
    if not required.issubset(byoc) or byoc["tenantRef"] != tenant_ref:
        raise PermissionError("ssh_ref is not reviewed for this tenant")
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", str(byoc["hostFingerprint"])):
        raise ValueError("reviewed SSH endpoint has an invalid host fingerprint")
    return endpoint


BYOC_PROBE_COMMAND = r'''set -eu
K="sudo k3s kubectl"
uid=$($K get namespace kube-system -o jsonpath='{.metadata.uid}')
version=$($K version -o json | python3 -c 'import json,sys; print(json.load(sys.stdin)["serverVersion"]["gitVersion"])')
issuer=$($K get --raw /.well-known/openid-configuration | python3 -c 'import json,sys; print(json.load(sys.stdin)["issuer"])')
ca=$($K get configmap -n kube-public kube-root-ca.crt -o jsonpath='{.data.ca\.crt}' | openssl x509 -pubkey -noout | openssl pkey -pubin -outform DER | sha256sum | cut -d' ' -f1)
agent=$($K get deploy -A -l app.kubernetes.io/name=among-clusters-agent -o json 2>/dev/null || printf '{"items":[]}')
gateway=$($K get pods -A -l app.kubernetes.io/name=among-clusters-gateway -o json 2>/dev/null || printf '{"items":[]}')
identity=$($K get secret -n among-clusters among-clusters-agent-identity -o jsonpath='{.metadata.name}|{.metadata.uid}|{.metadata.creationTimestamp}' 2>/dev/null || true)
nodes=$($K get nodes -o json)
python3 - "$uid" "$version" "$issuer" "$ca" "$agent" "$gateway" "$identity" "$nodes" <<'PY'
import json,sys
uid,version,issuer,ca,agent,gateway,identity,nodes=sys.argv[1:]
def workloads(raw):
  rows=[]
  for item in json.loads(raw).get("items",[]):
    meta,status,spec=item.get("metadata",{}),item.get("status",{}),item.get("spec",{})
    rows.append({"namespace":meta.get("namespace"),"name":meta.get("name"),"ready":status.get("readyReplicas",0),"desired":spec.get("replicas",1),"clusterID":next((e.get("value") for c in spec.get("template",{}).get("spec",{}).get("containers",[]) for e in c.get("env",[]) if e.get("name")=="CLUSTER_ID"),None)})
  return rows
secret={}
if identity:
  name,secret_uid,created=identity.split("|",2); secret={"name":name,"uid":secret_uid,"createdAt":created}
capacity={"nodes":[]}
for node in json.loads(nodes).get("items",[]):
  capacity["nodes"].append({"name":node.get("metadata",{}).get("name"),**{k:node.get("status",{}).get("capacity",{}).get(k) for k in ("cpu","memory","ephemeral-storage")}})
print(json.dumps({"cluster":{"uid":uid,"distribution":"k3s","version":version,"issuer":issuer,"caPublicKeyDigest":"sha256:"+ca,"capacity":capacity},"amongClusters":{"agents":workloads(agent),"gateways":workloads(gateway),"identitySecret":secret}}))
PY'''


def ssh_host_fingerprint(endpoint: dict[str, Any]) -> str:
    scan = subprocess.run(["ssh-keyscan", "-T", "10", "-t", "ed25519", endpoint["address"]],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=False)
    if scan.returncode or not scan.stdout:
        raise ServiceError("unable to read reviewed SSH host key")
    key = subprocess.run(["ssh-keygen", "-lf", "-", "-E", "sha256"], input=scan.stdout,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5, check=False)
    match = re.search(rb"(SHA256:[A-Za-z0-9+/]{43})", key.stdout)
    if key.returncode or not match:
        raise ServiceError("unable to calculate SSH host fingerprint")
    return match.group(1).decode()


def byoc_probe(endpoint: dict[str, Any]) -> dict[str, Any]:
    fingerprint = ssh_host_fingerprint(endpoint)
    expected = endpoint["byoc"]["hostFingerprint"]
    if not hmac.compare_digest(fingerprint, expected):
        raise ServiceError("SSH host fingerprint does not match reviewed endpoint")
    result = command_result(byoc_ssh_argv(endpoint, BYOC_PROBE_COMMAND), None, 60)
    if result["exit_code"]:
        raise ServiceError("reviewed SSH Kubernetes probe failed")
    try:
        probe = json.loads(result["stdout"].strip().splitlines()[-1])
    except (ValueError, KeyError, IndexError) as exc:
        raise ServiceError("reviewed SSH Kubernetes probe returned invalid data") from exc
    probe["ssh"] = {"hostFingerprint": fingerprint, "sshRef": endpoint["id"]}
    return probe


def byoc_agent_health(probe: dict[str, Any], cluster_id: str) -> dict[str, Any]:
    agents = probe.get("amongClusters", {}).get("agents", [])
    matching = [row for row in agents if row.get("clusterID") == cluster_id]
    ready = bool(matching and all(int(row.get("ready", 0)) >= int(row.get("desired", 1)) for row in matching))
    return {"agent": "Ready" if ready else "NotReady", "clusterID": cluster_id,
            "gateway": "Ready" if probe.get("amongClusters", {}).get("gateways") else "Unknown"}


def render_byoc_agent(endpoint: dict[str, Any]) -> str:
    byoc = endpoint["byoc"]
    chart_ref = f"{BYOC_AGENT_CHART}@{BYOC_AGENT_CHART_DIGEST}"
    verify_ref = f"{BYOC_AGENT_CHART.removeprefix('oci://')}@{BYOC_AGENT_CHART_DIGEST}"
    verified = subprocess.run(["cosign", "verify", "--certificate-identity", BYOC_AGENT_CHART_IDENTITY,
                               "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com", verify_ref],
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=120, check=False)
    if verified.returncode:
        raise ServiceError("AmongClusters chart signature verification failed")
    repository, digest = BYOC_AGENT_IMAGE.rsplit("@", 1)
    values = json.dumps({"clusterID": byoc["clusterID"], "tenant": byoc["tenantRef"],
                         "trustDomain": "re8ch.internal",
                         "hubEndpoint": "https://among-clusters.service.re8ch.com",
                         "image": {"repository": repository, "digest": digest}})
    rendered = subprocess.run(["helm", "template", "among-clusters-agent", chart_ref,
                               "--namespace", "among-clusters", "--include-crds", "-f", "-"],
                              input=values.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=180, check=False)
    if rendered.returncode:
        raise ServiceError("AmongClusters chart rendering failed")
    return rendered.stdout.decode()


def reconcile_byoc_agent(endpoint: dict[str, Any], bootstrap_token: str, bootstrap_ref: str) -> None:
    manifest = render_byoc_agent(endpoint)
    token_data = base64.b64encode(bootstrap_token.encode()).decode()
    id_data = base64.b64encode(bootstrap_ref.encode()).decode()
    prefix = ("apiVersion: v1\nkind: Namespace\nmetadata:\n  name: among-clusters\n---\n"
              "apiVersion: v1\nkind: Secret\nmetadata:\n  name: among-clusters-invitation\n"
              "  namespace: among-clusters\n  annotations:\n    re8ch.com/single-use: 'true'\n"
              f"type: Opaque\ndata:\n  invitation-id: {id_data}\n  token: {token_data}\n---\n")
    result = command_result(byoc_ssh_argv(endpoint, "sudo k3s kubectl apply --server-side --field-manager=re8ch-byoc-enroll -f -"),
                            prefix + manifest, 300, capture_output=False)
    if result["exit_code"]:
        raise ServiceError("AmongClusters server-side apply failed")
    restarted = command_result(byoc_ssh_argv(endpoint, "sudo k3s kubectl -n among-clusters rollout restart deployment/among-clusters-agent"),
                               None, 60, capture_output=False)
    if restarted["exit_code"]:
        raise ServiceError("AmongClusters agent restart failed")


def schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    value: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        value["required"] = required
    return value


COMMON_TOOLS = [
    {"name": "activate_device", "description": "Exchange the current Dex login for a permanent device token that remains valid until deactivation.", "inputSchema": schema({"public_key": {"type": "string"}})},
    {"name": "deactivate_device", "description": "Permanently deactivate a device token by id.", "inputSchema": schema({"device_id": {"type": "string"}}, ["device_id"])},
    {"name": "device_status", "description": "Read non-secret device activation status.", "inputSchema": schema({"device_id": {"type": "string"}}, ["device_id"])},
    {"name": "operation_status", "description": "Read a completed operation result.", "inputSchema": schema({"operation_id": {"type": "string"}}, ["operation_id"])},
]

CLOUD_TOOLS = [
    {"name": "cluster_contexts", "description": "List configured Kubernetes contexts without returning kubeconfig data.", "inputSchema": schema({})},
    {"name": "nodes", "description": "List SSH node inventory and reachability metadata.", "inputSchema": schema({})},
    {"name": "kubectl_exec", "description": "Run kubectl with complete argv and optional stdin against a configured context.", "inputSchema": schema({"context": {"type": "string"}, "namespace": {"type": "string"}, "argv": {"type": "array", "items": {"type": "string"}}, "stdin": {"type": "string"}, "timeout_seconds": {"type": "integer"}}, ["context", "argv"])},
    {"name": "ssh_exec", "description": "Execute a command on an inventory node through server-held SSH credentials.", "inputSchema": schema({"node": {"type": "string"}, "command": {"type": "string"}, "timeout_seconds": {"type": "integer"}}, ["node", "command"])},
    {"name": "ssh_session_start", "description": "Start a long-running SSH command session.", "inputSchema": schema({"node": {"type": "string"}, "command": {"type": "string"}}, ["node", "command"])},
    {"name": "ssh_session_poll", "description": "Poll a long-running SSH session.", "inputSchema": schema({"session_id": {"type": "string"}}, ["session_id"])},
    {"name": "ssh_session_write", "description": "Write base64 data to an SSH session stdin.", "inputSchema": schema({"session_id": {"type": "string"}, "data_base64": {"type": "string"}}, ["session_id", "data_base64"])},
    {"name": "ssh_session_terminate", "description": "Terminate an SSH session.", "inputSchema": schema({"session_id": {"type": "string"}}, ["session_id"])},
    {"name": "ssh_upload", "description": "Upload base64 file content to a node path.", "inputSchema": schema({"node": {"type": "string"}, "remote_path": {"type": "string"}, "data_base64": {"type": "string"}}, ["node", "remote_path", "data_base64"])},
    {"name": "ssh_download", "description": "Download a node file as base64.", "inputSchema": schema({"node": {"type": "string"}, "remote_path": {"type": "string"}}, ["node", "remote_path"])},
    {"name": "credential_catalog", "description": "List non-secret credential references, availability, and supported actions. Never returns credential material.", "inputSchema": schema({})},
    {"name": "ops_capsule_create", "description": "Authorize and sign a one-time node operation capsule bound to the current device identity.", "inputSchema": schema({"action": {"type": "string", "enum": ["shell", "file"]}, "node": {"type": "string"}, "command": {"type": "string"}, "credential_refs": {"type": "array", "items": {"type": "string"}}, "files": {"type": "array", "items": {"type": "object", "properties": {"remote_path": {"type": "string"}, "data_base64": {"type": "string"}}, "required": ["remote_path", "data_base64"], "additionalProperties": False}}}, ["action", "node"])},
    {"name": "ops_capsule_execute", "description": "Verify, atomically consume, and execute a signed capsule through the node runner.", "inputSchema": schema({"capsule": {"type": "object"}, "signature": {"type": "string"}}, ["capsule", "signature"])},
    {"name": "ops_capsule_run", "description": "Create and immediately execute a signed one-time node operation capsule.", "inputSchema": schema({"action": {"type": "string", "enum": ["shell", "file"]}, "node": {"type": "string"}, "command": {"type": "string"}, "credential_refs": {"type": "array", "items": {"type": "string"}}, "files": {"type": "array", "items": {"type": "object", "properties": {"remote_path": {"type": "string"}, "data_base64": {"type": "string"}}, "required": ["remote_path", "data_base64"], "additionalProperties": False}}}, ["action", "node"])},
    {"name": "ops_capsule_status", "description": "Read capsule lifecycle status without returning payload or credentials.", "inputSchema": schema({"capsule_id": {"type": "string"}}, ["capsule_id"])},
]

INFRA_TOOLS = [
    {"name": "infra_observe", "description": "Run the reviewed observation command for an infrastructure domain.", "inputSchema": schema({"domain": {"type": "string", "enum": ["cilium", "ceph", "pigsty", "harbor", "grafana", "github", "litellm"]}}, ["domain"])},
    {"name": "infra_execute", "description": "Run an authorized infrastructure command using server-side credentials.", "inputSchema": schema({"domain": {"type": "string", "enum": ["cilium", "ceph", "pigsty", "harbor", "grafana", "github"]}, "argv": {"type": "array", "items": {"type": "string"}}, "stdin": {"type": "string"}, "timeout_seconds": {"type": "integer"}}, ["domain", "argv"])},
    {"name": "harbor_users", "description": "List sanitized Harbor users through the native v2 API.", "inputSchema": schema({})},
    {"name": "harbor_projects", "description": "List sanitized Harbor projects through the native v2 API.", "inputSchema": schema({})},
    {"name": "harbor_robots", "description": "List sanitized Harbor robot accounts through the native v2 API.", "inputSchema": schema({})},
    {"name": "harbor_repositories", "description": "List repositories in one Harbor project.", "inputSchema": schema({"project": {"type": "string"}}, ["project"])},
    {"name": "harbor_artifacts", "description": "List artifacts and scan summaries in one repository.", "inputSchema": schema({"project": {"type": "string"}, "repository": {"type": "string"}}, ["project", "repository"])},
    {"name": "harbor_tenant_reconcile", "description": "Preview or apply one catalog tenant's private project, shared human account and Project Admin membership.", "inputSchema": schema({"tenant": {"type": "string"}, "apply": {"type": "boolean"}}, ["tenant"])},
    {"name": "harbor_user_update", "description": "Update a non-admin Harbor user's email and real name.", "inputSchema": schema({"user_id": {"type": "integer", "minimum": 1}, "email": {"type": "string"}, "realname": {"type": "string"}, "apply": {"type": "boolean"}}, ["user_id", "email", "realname"])},
    {"name": "harbor_tenant_password_rotate", "description": "Rotate one catalog tenant's shared user password into the broker and issue a one-time redemption URL.", "inputSchema": schema({"tenant": {"type": "string"}, "apply": {"type": "boolean"}}, ["tenant"])},
    {"name": "harbor_tenant_adoption_create", "description": "Issue a one-time HTTPS form for importing an existing catalog tenant Harbor password without passing it through MCP.", "inputSchema": schema({"tenant": {"type": "string"}}, ["tenant"])},
    {"name": "harbor_tenant_suspend", "description": "Suspend one tenant by removing its shared project membership and disabling project robots without deleting images.", "inputSchema": schema({"tenant": {"type": "string"}, "apply": {"type": "boolean"}}, ["tenant"])},
    {"name": "harbor_project_member_remove", "description": "Remove a Harbor project member without deleting the user or project.", "inputSchema": schema({"project": {"type": "string"}, "member_id": {"type": "integer", "minimum": 1}, "apply": {"type": "boolean"}}, ["project", "member_id"])},
    {"name": "harbor_robot_disable", "description": "Disable or enable a Harbor robot account.", "inputSchema": schema({"robot_id": {"type": "integer", "minimum": 1}, "disabled": {"type": "boolean"}, "apply": {"type": "boolean"}}, ["robot_id", "disabled"])},
    {"name": "harbor_artifact_scan", "description": "Request a Harbor vulnerability scan for one artifact.", "inputSchema": schema({"project": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}, "apply": {"type": "boolean"}}, ["project", "repository", "reference"])},
    {"name": "harbor_artifact_delete", "description": "Delete one explicitly selected Harbor artifact.", "inputSchema": schema({"project": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}, "apply": {"type": "boolean"}}, ["project", "repository", "reference"])},
    {"name": "grafana_inventory", "description": "Read sanitized Grafana organizations, folders, dashboards and datasource metadata through the native API.", "inputSchema": schema({})},
    {"name": "grafana_organization_get", "description": "Read one Grafana organization and its users without returning credentials.", "inputSchema": schema({"organization_id": {"type": "integer", "minimum": 1}}, ["organization_id"])},
    {"name": "kubernetes_workload_inventory", "description": "Read sanitized Kubernetes workload readiness for Headlamp-compatible control-plane views.", "inputSchema": schema({"namespace": {"type": "string"}})},
    {"name": "kubernetes_recent_events", "description": "Read recent Kubernetes warning events for a namespace or the complete cluster.", "inputSchema": schema({"namespace": {"type": "string"}})},
    {"name": "litellm_gateway_status", "description": "Read the cluster LiteLLM liveness and readiness endpoints without exposing credentials.", "inputSchema": schema({})},
    {"name": "litellm_models", "description": "List models exposed by the cluster LiteLLM gateway using its server-held credential.", "inputSchema": schema({})},
    {"name": "litellm_spend", "description": "Read LiteLLM aggregate spend data using its server-held credential.", "inputSchema": schema({})},
    {"name": "mihomos_cluster_status", "description": "Return the sanitized Mihomos provider/consumer status used by the Headlamp Mihomos Cluster plugin.", "inputSchema": schema({})},
    {"name": "public_edge_status", "description": "Return PublicEdge candidates and accepted public HTTPRoutes without changing DNS or routing.", "inputSchema": schema({})},
    {"name": "advanced_fabric_status", "description": "Return the sanitized node fabric status used by the Headlamp Advanced Fabrics plugin.", "inputSchema": schema({})},
    {"name": "cilium_helm_app_status", "description": "Return Cilium Helm release metadata and workload readiness without exposing Helm Secret payloads.", "inputSchema": schema({})},
    {"name": "rook_csi_app_status", "description": "Return Rook/Ceph CSI Helm release metadata and workload readiness without exposing Helm Secret payloads.", "inputSchema": schema({})},
    {"name": "mihomos_node_configure", "description": "Preview or apply constrained Mihomos node role labels.", "inputSchema": schema({"node": {"type": "string"}, "geo": {"type": "string", "enum": ["cn", "global"]}, "exit": {"type": "string", "enum": ["none", "cn", "global"]}, "apply": {"type": "boolean"}}, ["node", "geo", "exit"])},
    {"name": "mihomos_rule_configure", "description": "Preview or apply a validated domain-suffix rule before MATCH in a Mihomos node profile.", "inputSchema": schema({"profile": {"type": "string", "enum": ["cn", "global"]}, "domain_suffix": {"type": "string"}, "action": {"type": "string", "enum": ["DIRECT", "GLOBAL", "CN"]}, "present": {"type": "boolean"}, "apply": {"type": "boolean"}}, ["profile", "domain_suffix", "action"])},
    {"name": "advanced_fabric_node_configure", "description": "Preview or apply bounded AdvancedFabric per-node rate and traffic limits.", "inputSchema": schema({"node": {"type": "string"}, "uplink_mbps": {"type": "integer", "minimum": 1, "maximum": 100000}, "monthly_traffic_limit_gib": {"type": "integer", "minimum": 1, "maximum": 10000000}, "apply": {"type": "boolean"}}, ["node"])},
    {"name": "public_edge_candidate_configure", "description": "Preview or apply constrained PublicEdge candidate capacity, priority, lifecycle, and service classes.", "inputSchema": schema({"candidate": {"type": "string"}, "capacity_mbps": {"type": "integer", "minimum": 1, "maximum": 100000}, "priority": {"type": "integer", "minimum": -100000, "maximum": 100000}, "enabled": {"type": "boolean"}, "draining": {"type": "boolean"}, "service_classes": {"type": "array", "items": {"type": "string", "enum": ["api", "db-ro", "db-rw", "web", "registry"]}}, "apply": {"type": "boolean"}}, ["candidate"])},
    {"name": "public_edge_service_configure", "description": "Preview or register/update a public hostname and its ExternalDNS-only publication authority.", "inputSchema": schema({"hostname": {"type": "string"}, "service": {"type": "string"}, "service_class": {"type": "string", "enum": ["api", "db-ro", "db-rw", "web", "registry"]}, "probe_path": {"type": "string"}, "publication_namespace": {"type": "string"}, "publication_name": {"type": "string"}, "present": {"type": "boolean"}, "apply": {"type": "boolean"}}, ["hostname", "service", "service_class", "publication_namespace", "publication_name"])},
    {"name": "public_edge_candidate_policy_configure", "description": "Preview or apply bounded Candidate Selection scoring weights.", "inputSchema": schema({"capacity_weight": {"type": "integer", "minimum": 0, "maximum": 10000}, "local_area_bonus": {"type": "integer", "minimum": 0, "maximum": 10000000}, "priority_weight": {"type": "integer", "minimum": 0, "maximum": 10000}, "latency_divisor_ms": {"type": "integer", "minimum": 1, "maximum": 60000}, "latency_penalty_cap": {"type": "integer", "minimum": 0, "maximum": 100000}, "local_node_bonus": {"type": "integer", "minimum": 0, "maximum": 100000}, "apply": {"type": "boolean"}})},
    {"name": "cilium_helm_app_configure", "description": "Preview or apply a safe Cilium dynamic configuration field; does not change operator replica count.", "inputSchema": schema({"key": {"type": "string", "enum": ["debug", "enable-hubble", "enable-bgp-control-plane-status-report", "bpf-events-drop-enabled", "bpf-events-policy-verdict-enabled", "bpf-events-trace-enabled"]}, "value": {"type": "boolean"}, "apply": {"type": "boolean"}}, ["key", "value"])},
    {"name": "rook_csi_app_configure", "description": "Preview or apply a safe Rook operator configuration field.", "inputSchema": schema({"key": {"type": "string", "enum": ["ROOK_LOG_LEVEL", "ROOK_CEPH_COMMANDS_TIMEOUT_SECONDS", "ROOK_ENABLE_DISCOVERY_DAEMON"]}, "value": {"type": "string"}, "apply": {"type": "boolean"}}, ["key", "value"])},
]

TENANT_TOOLS = [
    {"name": "harbor_tenant_repositories", "description": "List repositories using a tenant-bound Harbor credential reference.", "inputSchema": schema({"tenant": {"type": "string"}, "credential_ref": {"type": "string"}}, ["tenant", "credential_ref"])},
    {"name": "harbor_tenant_artifacts", "description": "List artifacts in the credential-bound tenant project.", "inputSchema": schema({"tenant": {"type": "string"}, "credential_ref": {"type": "string"}, "repository": {"type": "string"}}, ["tenant", "credential_ref", "repository"])},
    {"name": "harbor_tenant_robot_create", "description": "Create a finite-duration project robot and store its secret without returning it.", "inputSchema": schema({"tenant": {"type": "string"}, "credential_ref": {"type": "string"}, "name": {"type": "string"}, "permission": {"type": "string", "enum": ["pull", "build-push", "project-admin"]}, "duration_days": {"type": "integer", "minimum": 1, "maximum": 365}, "apply": {"type": "boolean"}}, ["tenant", "credential_ref", "name", "permission"])},
    {"name": "harbor_tenant_robot_disable", "description": "Disable a robot in the credential-bound tenant project.", "inputSchema": schema({"tenant": {"type": "string"}, "credential_ref": {"type": "string"}, "robot_id": {"type": "integer", "minimum": 1}, "apply": {"type": "boolean"}}, ["tenant", "credential_ref", "robot_id"])},
    {"name": "harbor_tenant_kubernetes_inject", "description": "Inject a Harbor dockerconfig into the same-named tenant namespace without returning credential material.", "inputSchema": schema({"tenant": {"type": "string"}, "credential_ref": {"type": "string"}, "secret_name": {"type": "string"}, "apply": {"type": "boolean"}}, ["tenant", "credential_ref", "secret_name"])},
    {"name": "harbor_tenant_browser_launch", "description": "Issue a short-lived single-use credential URL for a controlled browser login without returning the password through MCP.", "inputSchema": schema({"tenant": {"type": "string"}, "credential_ref": {"type": "string"}}, ["tenant", "credential_ref"])},
]

HARBOR_TENANT_TOOLS = [
    {"name": "tenant_human_access_issue", "description": "Issue a short-lived one-time browser link for a tenant-owned Harbor or Grafana human credential reference.", "inputSchema": schema({"credential_ref": {"type": "string"}}, ["credential_ref"])},
    {"name": "harbor_project_get", "description": "Read the authenticated tenant's Harbor project metadata and quota summary.", "inputSchema": schema({"credential_ref": {"type": "string"}}, ["credential_ref"])},
    {"name": "harbor_repository_list", "description": "List repositories in the authenticated tenant's Harbor project.", "inputSchema": schema({"credential_ref": {"type": "string"}}, ["credential_ref"])},
    {"name": "harbor_artifact_list", "description": "List artifacts, tags and scan summaries in a tenant repository.", "inputSchema": schema({"credential_ref": {"type": "string"}, "repository": {"type": "string"}}, ["credential_ref", "repository"])},
    {"name": "harbor_artifact_get", "description": "Read one artifact with tags, scan overview and OCI accessory metadata.", "inputSchema": schema({"credential_ref": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}}, ["credential_ref", "repository", "reference"])},
    {"name": "harbor_artifact_scan_start", "description": "Preview or request Harbor's native vulnerability scan for one artifact.", "inputSchema": schema({"credential_ref": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}, "apply": {"type": "boolean"}}, ["credential_ref", "repository", "reference"])},
    {"name": "harbor_vulnerability_report_get", "description": "Read Harbor's native vulnerability addition for one artifact.", "inputSchema": schema({"credential_ref": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}}, ["credential_ref", "repository", "reference"])},
    {"name": "harbor_sbom_get", "description": "Read Harbor's native SBOM addition for one artifact when the scanner provides it.", "inputSchema": schema({"credential_ref": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}}, ["credential_ref", "repository", "reference"])},
    {"name": "harbor_accessory_list", "description": "List OCI subject accessories such as signatures, attestations and SBOM artifacts.", "inputSchema": schema({"credential_ref": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}}, ["credential_ref", "repository", "reference"])},
    {"name": "harbor_tag_create", "description": "Preview or create a tag on an existing tenant artifact.", "inputSchema": schema({"credential_ref": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}, "tag": {"type": "string"}, "apply": {"type": "boolean"}}, ["credential_ref", "repository", "reference", "tag"])},
    {"name": "harbor_tag_delete", "description": "Preview or delete one explicitly selected tenant artifact tag.", "inputSchema": schema({"credential_ref": {"type": "string"}, "repository": {"type": "string"}, "reference": {"type": "string"}, "tag": {"type": "string"}, "apply": {"type": "boolean"}}, ["credential_ref", "repository", "reference", "tag"])},
    {"name": "harbor_audit_log_list", "description": "Read the authenticated tenant project's sanitized Harbor audit events.", "inputSchema": schema({"credential_ref": {"type": "string"}}, ["credential_ref"])},
    {"name": "github_source_credential_issue", "description": "Admin: preview or mint a short-lived, revision- and repository-bound GitHub App source authorization. Apply requires the exact preview plan hash and returns only an opaque credential reference.", "inputSchema": schema({"repository": {"type": "string", "pattern": "^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"}, "revision": {"type": "string", "pattern": "^[a-f0-9]{40}$"}, "purpose": {"type": "string", "enum": ["runtime-image-build"]}, "requested_ttl_seconds": {"type": "integer", "minimum": 60, "maximum": 600, "default": 600}, "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128}, "plan_hash": {"type": "string", "pattern": "^[a-f0-9]{64}$"}, "apply": {"type": "boolean"}}, ["repository", "revision", "purpose", "idempotency_key"])},
    {"name": "github_source_credential_revoke", "description": "Admin: preview or revoke one repository-, revision-, and purpose-bound source authorization and delete its broker Secret. Apply requires the exact preview plan hash.", "inputSchema": schema({"credential_ref": {"type": "string", "pattern": "^credential://github-source/[a-z0-9][a-z0-9._-]*/[a-f0-9]{32}$"}, "repository": {"type": "string", "pattern": "^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"}, "revision": {"type": "string", "pattern": "^[a-f0-9]{40}$"}, "purpose": {"type": "string", "enum": ["runtime-image-build"]}, "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128}, "plan_hash": {"type": "string", "pattern": "^[a-f0-9]{64}$"}, "apply": {"type": "boolean"}}, ["credential_ref", "repository", "revision", "purpose", "idempotency_key"])},
    {"name": "github_source_credential_audit_list", "description": "Admin: list non-secret source authorization issuance and revocation evidence for the authenticated tenant.", "inputSchema": schema({"limit": {"type": "integer", "minimum": 1, "maximum": 100}})},
    {"name": "harbor_build_start", "description": "Start an isolated BuildKit build with mandatory SBOM and provenance attestations, optional signing and Harbor scan.", "inputSchema": schema({"credential_ref": {"type": "string"}, "source_credential_ref": {"type": "string", "description": "Optional opaque repository-bound GitHub source authorization; raw tokens are forbidden"}, "context": {"type": "string"}, "revision": {"type": "string"}, "dockerfile": {"type": "string"}, "repository": {"type": "string"}, "tag": {"type": "string"}, "platforms": {"type": "array", "items": {"type": "string", "enum": ["linux/amd64", "linux/arm64"]}, "maxItems": 2}, "build_args": {"type": "object", "additionalProperties": {"type": "string"}}, "sign": {"type": "boolean"}, "scan": {"type": "boolean"}, "idempotency_key": {"type": "string"}, "apply": {"type": "boolean"}}, ["credential_ref", "context", "repository", "tag", "idempotency_key"])},
    {"name": "harbor_build_get", "description": "Read one tenant build, attestation, signature and scan operation summary.", "inputSchema": schema({"operation_id": {"type": "string"}}, ["operation_id"])},
    {"name": "harbor_build_list", "description": "List the authenticated tenant's supply-chain operations.", "inputSchema": schema({})},
    {"name": "harbor_build_cancel", "description": "Preview or cancel one authenticated tenant build.", "inputSchema": schema({"operation_id": {"type": "string"}, "apply": {"type": "boolean"}}, ["operation_id"])},
]

TENANT_INFRA_TOOLS = [
    {"name": "tenant_create", "description": "Create a named tenant identity boundary. Protected admin identity is never created through this tool.", "inputSchema": schema({"tenant_ref": {"type": "string"}, "display_name": {"type": "string"}, "identity_ref": {"type": "string"}}, ["tenant_ref", "display_name", "identity_ref"])},
    {"name": "tenant_list", "description": "List tenant identity boundaries. Only the protected admin tenant may call this tool.", "inputSchema": schema({})},
    {"name": "tenant_visibility_update", "description": "Change tenant visibility without exposing an application's native ACL model.", "inputSchema": schema({"tenant_ref": {"type": "string"}, "visibility": {"type": "string", "enum": ["Private", "Tenant", "Shared"]}}, ["tenant_ref", "visibility"])},
    {"name": "tenant_delete", "description": "Start deletion of a non-admin tenant and revoke its grants before adapter cleanup.", "inputSchema": schema({"tenant_ref": {"type": "string"}}, ["tenant_ref"])},
    {"name": "service_catalog_list", "description": "List service classes backed by a service-instance controller, plans, regions, parameters and meters; listing does not prove provider health. For Kubernetes, volumes, readiness and other tenant operations call tenant_self_service_capabilities; use dynamic_skill_search for reviewed internal workflows.", "inputSchema": schema({})},
    {"name": "service_instance_plan", "description": "Validate and preview a tenant-scoped instance for a live service class from service_catalog_list. For volumes and workloads use tenant_claim_plan instead.", "inputSchema": schema({"name": {"type": "string"}, "spec": {"type": "object"}}, ["name", "spec"])},
    {"name": "service_instance_create", "description": "Create a tenant instance only for a live service class from service_catalog_list. For volumes and workloads use tenant_claim_create; intent-only classes are rejected.", "inputSchema": schema({"name": {"type": "string"}, "spec": {"type": "object"}, "idempotency_key": {"type": "string"}}, ["name", "spec", "idempotency_key"])},
    {"name": "service_instance_get", "description": "Read one service instance owned by the authenticated tenant.", "inputSchema": schema({"resource_ref": {"type": "string"}}, ["resource_ref"])},
    {"name": "service_instance_list", "description": "List service instances owned by the authenticated tenant.", "inputSchema": schema({})},
    {"name": "service_instance_update", "description": "Update the desired specification of a tenant service instance idempotently.", "inputSchema": schema({"resource_ref": {"type": "string"}, "spec": {"type": "object"}, "idempotency_key": {"type": "string"}}, ["resource_ref", "spec", "idempotency_key"])},
    {"name": "service_instance_suspend", "description": "Suspend a tenant service instance without deleting retained data.", "inputSchema": schema({"resource_ref": {"type": "string"}, "idempotency_key": {"type": "string"}}, ["resource_ref", "idempotency_key"])},
    {"name": "service_instance_resume", "description": "Resume a suspended tenant service instance.", "inputSchema": schema({"resource_ref": {"type": "string"}, "idempotency_key": {"type": "string"}}, ["resource_ref", "idempotency_key"])},
    {"name": "service_instance_delete", "description": "Soft-delete a tenant service instance and retain recoverable data for the controller retention period.", "inputSchema": schema({"resource_ref": {"type": "string"}, "idempotency_key": {"type": "string"}}, ["resource_ref", "idempotency_key"])},
    {"name": "service_binding_create", "description": "Create an opaque tenant binding; credential material is never returned. Harbor kubernetes:image-pull-secret bindings require namespace and secretName parameters.", "inputSchema": schema({"resource_ref": {"type": "string"}, "binding_type": {"type": "string"}, "parameters": {"type": "object"}}, ["resource_ref", "binding_type"])},
    {"name": "service_binding_list", "description": "List bindings owned by the authenticated tenant.", "inputSchema": schema({"resource_ref": {"type": "string"}})},
    {"name": "service_binding_revoke", "description": "Revoke a tenant binding and its opaque credential reference.", "inputSchema": schema({"binding_ref": {"type": "string"}}, ["binding_ref"])},
    {"name": "usage_summary_get", "description": "Return unpriced usage totals for the authenticated tenant.", "inputSchema": schema({"resource_ref": {"type": "string"}})},
    {"name": "usage_events_list", "description": "List accepted unpriced UsageEvents for the authenticated tenant.", "inputSchema": schema({"resource_ref": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 500}})},
    {"name": "operation_get", "description": "Read an immutable tenant operation record.", "inputSchema": schema({"operation_id": {"type": "string"}}, ["operation_id"])},
]

EXPLORATION_SPEC_SCHEMA = {
    "type": "object",
    "properties": {
        "timeRange": {"type": "object"}, "queries": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "object"}},
        "pipeline": {"type": "array", "items": {"type": "object"}}, "indicators": {"type": "array", "items": {"type": "object"}},
        "visualization": {"type": "object"},
    },
    "required": ["queries"], "additionalProperties": False,
}

GRAFANA_TENANT_TOOLS = [
    {"name": "grafana_capability_list", "description": "List Grafana-native, datasource-plugin, and RE8CH-derived capabilities with API generation, version, DataFrame contract, availability, limitations, and canary evidence.", "inputSchema": schema({})},
    {"name": "grafana_capability_get", "description": "Read one reviewed Grafana capability contract by stable capability ID.", "inputSchema": schema({"capability_id": {"type": "string"}}, ["capability_id"])},
    {"name": "grafana_datasource_list", "description": "List query capabilities for datasources visible in the authenticated tenant Grafana organization.", "inputSchema": schema({})},
    {"name": "grafana_datasource_get", "description": "Read sanitized metadata for one tenant-visible Grafana datasource.", "inputSchema": schema({"datasource_uid": {"type": "string"}}, ["datasource_uid"])},
    {"name": "grafana_query", "description": "Run bounded tenant-scoped datasource queries through Grafana and return normalized DataFrames.", "inputSchema": schema({"spec": EXPLORATION_SPEC_SCHEMA}, ["spec"])},
    {"name": "grafana_analyze", "description": "Apply deterministic reduce, merge, math, normalize, or filter operations to numeric series.", "inputSchema": schema({
        "series": {"type": "object", "additionalProperties": {"type": "array", "items": {"type": "number"}}},
        "pipeline": {"type": "array", "items": {"type": "object"}}, "result_ref": {"type": "string"},
    })},
    {"name": "grafana_indicators", "description": "Calculate moving average, EMA, change rate, volatility, z-score, slope, trend, and quantiles.", "inputSchema": schema({"values": {"type": "array", "items": {"type": "number"}}, "indicators": {"type": "array", "items": {"type": "object"}}, "result_ref": {"type": "string"}}, ["indicators"])},
    {"name": "grafana_correlate", "description": "Calculate Pearson, Spearman, and lag correlations, or list native Grafana datasource correlations.", "inputSchema": schema({"left": {"type": "array", "items": {"type": "number"}}, "right": {"type": "array", "items": {"type": "number"}}, "method": {"type": "string", "enum": ["pearson", "spearman"]}, "max_lag": {"type": "integer", "minimum": 0, "maximum": 100}, "datasource_uid": {"type": "string"}})},
    {"name": "grafana_render", "description": "Render an existing tenant panel or an ephemeral dashboard to a short-lived PNG resource reference.", "inputSchema": schema({"dashboard_uid": {"type": "string"}, "dashboard": {"type": "object"}, "panel_id": {"type": "integer", "minimum": 1}, "from": {"type": ["string", "integer"]}, "to": {"type": ["string", "integer"]}, "width": {"type": "integer", "minimum": 320, "maximum": 2400}, "height": {"type": "integer", "minimum": 200, "maximum": 1600}}, ["panel_id"])},
    {"name": "grafana_exploration_save", "description": "Explicitly save an AI exploration dashboard in the authenticated tenant organization.", "inputSchema": schema({"dashboard": {"type": "object"}, "folder_uid": {"type": "string"}, "message": {"type": "string"}, "idempotency_key": {"type": "string"}}, ["dashboard", "idempotency_key"])},
    {"name": "grafana_exploration_delete", "description": "Explicitly delete a saved AI exploration dashboard owned by the authenticated tenant.", "inputSchema": schema({"dashboard_uid": {"type": "string"}}, ["dashboard_uid"])},
]

TENANT_ADMIN_NAMES = {"tenant_create", "tenant_list", "tenant_visibility_update", "tenant_delete", "byoc_registration_list", "byoc_connection_approve", "byoc_connection_revoke", "byoc_ssh_enroll"}
DYNAMIC_SKILL_ADMIN_TOOLS = [
    {"name": "dynamic_skill_pending", "description": "List tenant workflow drafts awaiting platform review.", "inputSchema": schema({})},
    {"name": "dynamic_skill_publish", "description": "Publish a reviewed platform-wide or tenant-specific workflow directly.", "inputSchema": schema({"target_tenant": {"type": "string"}, "name": {"type": "string"}, "description": {"type": "string"}, "workflow": {"type": "string"}}, ["target_tenant", "name", "description", "workflow"])},
    {"name": "dynamic_skill_review", "description": "Approve or reject a submitted tenant workflow draft.", "inputSchema": schema({"skill_ref": {"type": "string"}, "publish": {"type": "boolean"}}, ["skill_ref", "publish"])},
    {"name": "dynamic_skill_revoke", "description": "Revoke a published workflow version.", "inputSchema": schema({"skill_ref": {"type": "string"}}, ["skill_ref"])},
]
TENANT_CONSUMER_NAMES = {"service_catalog_list", "service_instance_plan", "service_instance_create", "service_instance_get", "service_instance_list", "service_instance_update", "service_instance_suspend", "service_instance_resume", "service_instance_delete", "service_binding_create", "service_binding_list", "service_binding_revoke", "usage_summary_get", "usage_events_list", "operation_get"}
TENANT_CLAIM_TOOLS = [
    {"name": "tenant_capabilities_list", "description": "List the active organization's current grant entitlements alongside compute and volume claim contracts. A grant is permission, not proof that a provider is healthy or an instance is Ready. For resource operations and Ready namespaces call tenant_self_service_capabilities; search dynamic_skill_search for reviewed workflows.", "inputSchema": schema({})},
    {"name": "tenant_claim_plan", "description": "Normalize and quota-check a claim without changing cluster state; returns the claimHash required by writes.", "inputSchema": schema({"claim": {"type": "object"}}, ["claim"])},
    {"name": "tenant_claim_create", "description": "Create an already planned tenant claim idempotently within the authenticated tenant.", "inputSchema": schema({"claim": {"type": "object"}, "claim_hash": {"type": "string"}}, ["claim", "claim_hash"])},
    {"name": "tenant_claim_get", "description": "Read one claim and its workload, volume or public endpoint binding.", "inputSchema": schema({"name": {"type": "string"}}, ["name"])},
    {"name": "tenant_claim_list", "description": "List claims owned by the authenticated tenant.", "inputSchema": schema({})},
    {"name": "tenant_claim_update", "description": "Scale or roll a Deployment, or expand a volume, using a fresh claimHash. Job parameters are immutable.", "inputSchema": schema({"name": {"type": "string"}, "claim": {"type": "object"}, "claim_hash": {"type": "string"}, "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128}}, ["name", "claim", "claim_hash", "idempotency_key"])},
    {"name": "tenant_claim_renew", "description": "Renew a claim TTL from now without per-request approval.", "inputSchema": schema({"name": {"type": "string"}, "ttl_seconds": {"type": "integer", "minimum": 300, "maximum": 2592000}, "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128}}, ["name", "ttl_seconds", "idempotency_key"])},
    {"name": "tenant_claim_cancel", "description": "Release compute children; independent volume data remains retained.", "inputSchema": schema({"name": {"type": "string"}, "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128}}, ["name", "idempotency_key"])},
    {"name": "tenant_usage_summary_get", "description": "Return auditable, unpriced showback records joined by tenant claim UID.", "inputSchema": schema({"claim_name": {"type": "string"}})},
]
TENANT_KUBERNETES_TOOLS = [
    {"name": "tenant_namespace_list", "description": "List namespaces owned by the authenticated tenant.", "inputSchema": schema({})},
    {"name": "tenant_namespace_create", "description": "Request creation of a namespace allowed by the authenticated tenant namespace policy; optional TTL expires a PR environment after at most seven days.", "inputSchema": schema({"namespace": {"type": "string"}, "ttlSeconds": {"type": "integer", "minimum": 300, "maximum": 604800}}, ["namespace"])},
    {"name": "tenant_namespace_delete", "description": "Request deletion of a non-default namespace owned by the authenticated tenant.", "inputSchema": schema({"namespace": {"type": "string"}, "apply": {"type": "boolean"}}, ["namespace"])},
    {"name": "tenant_kubernetes_get", "description": "Read a non-secret Kubernetes object. Ordinary tenants are limited to allowlisted kinds in their Ready namespaces; the verified Admin Meta tenant uses this same interface for any API resource across the directly connected cluster. Secret values are never returned.", "inputSchema": schema({"kind": {"type": "string"}, "name": {"type": "string"}, "namespace": {"type": "string"}}, ["kind"])},
    {"name": "tenant_kubernetes_apply", "description": "Preview or server-side apply one Kubernetes object. Ordinary tenants remain limited to allowlisted objects in Ready namespaces; the verified Admin Meta tenant uses this same interface for namespaced or cluster-scoped resources. Explicit apply=true is required to persist.", "inputSchema": schema({"object": {"type": "object"}, "namespace": {"type": "string"}, "apply": {"type": "boolean"}}, ["object"])},
    {"name": "tenant_kubernetes_delete", "description": "Preview or delete one Kubernetes object. Ordinary tenants remain limited to allowlisted objects in Ready namespaces; the verified Admin Meta tenant uses this same interface for namespaced or cluster-scoped resources. Explicit apply=true is required to delete.", "inputSchema": schema({"kind": {"type": "string"}, "name": {"type": "string"}, "namespace": {"type": "string"}, "apply": {"type": "boolean"}}, ["kind", "name"])},
]

TENANT_KUBERNETES_KINDS = {
    ("v1", "ConfigMap"), ("v1", "PersistentVolumeClaim"), ("v1", "Service"),
    ("v1", "ServiceAccount"), ("apps/v1", "Deployment"), ("apps/v1", "StatefulSet"),
    ("apps/v1", "DaemonSet"), ("batch/v1", "Job"), ("batch/v1", "CronJob"),
    ("autoscaling/v2", "HorizontalPodAutoscaler"), ("policy/v1", "PodDisruptionBudget"),
    ("rbac.authorization.k8s.io/v1", "Role"), ("rbac.authorization.k8s.io/v1", "RoleBinding"),
}
TENANT_KUBERNETES_READ_KINDS = {kind.lower(): (api_version, kind) for api_version, kind in TENANT_KUBERNETES_KINDS}
TENANT_KUBERNETES_READ_KINDS.update({kind: ("v1", kind) for kind in ("pod", "pods", "event", "events", "endpoint", "endpoints")})
TENANT_KUBERNETES_READ_KINDS.update({kind: ("apps/v1", kind) for kind in ("replicaset", "replicasets")})
DATABASE_BINDING_TEMPLATE = '{{range .items}}{{.metadata.name}}{{"\\t"}}{{.metadata.uid}}{{"\\t"}}{{index .metadata.labels "re8ch.com/database"}}{{"\\t"}}{{index .metadata.annotations "re8ch.com/credential-status"}}{{"\\t"}}{{index .metadata.annotations "re8ch.com/database-state"}}{{"\\t"}}{{range $key, $_ := .data}}{{$key}}{{","}}{{end}}{{"\\n"}}{{end}}'


def parse_tenant_database_bindings(output: str, tenant: str, namespace: str) -> dict[str, Any]:
    items = []
    for line in output.strip().splitlines():
        fields = line.split("\t", 5)
        if (len(fields) != 6 or not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", fields[0])
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", fields[2]) or not fields[1]):
            raise PermissionError("invalid database credential metadata response")
        credential_state = fields[3] if fields[3] in {"complete", "partial"} else "unverified"
        database_state = fields[4]
        if credential_state != "complete" or database_state not in {"Ready", "Unavailable"}:
            database_state = "unverified"
        keys = sorted(key for key in fields[5].rstrip(",").split(",") if key)
        if any(not re.fullmatch(r"[A-Za-z0-9._-]+", key) for key in keys):
            raise PermissionError("invalid database credential key metadata")
        items.append({"database": fields[2], "secretRef": namespace + "/" + fields[0], "secretUID": fields[1], "keys": keys, "credentialState": credential_state, "databaseState": database_state})
    return {"tenantRef": tenant, "namespace": namespace, "kind": "databasecredential", "items": items}
TENANT_BYOC_TOOLS = [
    {"name": "byoc_cluster_register", "description": "Register an outbound-only BYOC cluster identity for admin approval.", "inputSchema": schema({"cluster_uid": {"type": "string"}, "region_ref": {"type": "string"}, "issuer": {"type": "string"}, "public_key": {"type": "string"}, "capabilities": {"type": "array", "items": {"type": "string"}}}, ["cluster_uid", "region_ref", "issuer", "public_key"])},
    {"name": "byoc_registration_list", "description": "List cluster registrations visible to the current plane.", "inputSchema": schema({"tenant_ref": {"type": "string"}})},
    {"name": "byoc_connection_list", "description": "List authenticated cluster connections visible to the current tenant.", "inputSchema": schema({})},
    {"name": "byoc_connection_approve", "description": "Approve one pending registration and issue a workload identity reference.", "inputSchema": schema({"registration_ref": {"type": "string"}}, ["registration_ref"])},
    {"name": "byoc_connection_revoke", "description": "Revoke a cluster connection; offline clusters enter RevocationPending.", "inputSchema": schema({"tenant_ref": {"type": "string"}, "connection_ref": {"type": "string"}, "offline": {"type": "boolean"}}, ["tenant_ref", "connection_ref"])},
    {"name": "byoc_ssh_enroll", "description": "Plan, execute or inspect a reviewed SSH bootstrap into an AmongClusters-managed BYOC connection.", "inputSchema": schema({"phase": {"type": "string", "enum": ["plan", "execute", "status"]}, "tenant_ref": {"type": "string"}, "ssh_ref": {"type": "string"}, "idempotency_key": {"type": "string", "minLength": 8}, "plan_hash": {"type": "string", "pattern": "^sha256:[a-f0-9]{64}$"}}, ["phase", "tenant_ref", "ssh_ref", "idempotency_key"])},
]

ARTCHAIS_CLUSTER_TOOLS = [
    {"name": "artc_kubernetes_read", "description": "Read an allowlisted, non-secret Kubernetes resource from the Artchais artc cluster using the caller's tenant role.", "inputSchema": schema({"resource": {"type": "string"}, "name": {"type": "string"}, "namespace": {"type": "string"}}, ["resource"])},
    {"name": "artc_kubernetes_apply", "description": "Preview or apply one allowlisted namespaced object to the Artchais namespace. Operator or admin role is required and apply=true is explicit.", "inputSchema": schema({"object": {"type": "object"}, "apply": {"type": "boolean"}}, ["object"])},
    {"name": "artc_kubernetes_admin", "description": "Preview or run a bounded kubectl argv against artc using the admin grant. Credential export, Secret access, exec and proxy commands are always denied.", "inputSchema": schema({"argv": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 128}, "stdin": {"type": "string", "maxLength": 1048576}, "apply": {"type": "boolean"}, "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 600}}, ["argv"])},
]

ORCHESTRA_TOOLS = [
    {"name": "orchestra_service_status", "description": "Read application service health.", "inputSchema": schema({"service": {"type": "string", "enum": ["teable", "litellm", "opensandbox", "codex"]}}, ["service"])},
    {"name": "orchestra_request", "description": "Call an application API using a server-side service credential reference. OpenSandbox calls may carry stable tenant, task, trace and tenant-tool resource references for metering.", "inputSchema": schema({"service": {"type": "string", "enum": ["teable", "litellm", "opensandbox", "codex"]}, "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]}, "path": {"type": "string"}, "body": {}, "tenant_ref": {"type": "string"}, "resource_ref": {"type": "string"}, "tool_resource_ref": {"type": "string"}, "task_id": {"type": "string"}, "trace_id": {"type": "string"}}, ["service", "method", "path"])},
    {"name": "link_execution", "description": "Validate and return the stable cross-system execution identity chain.", "inputSchema": schema({"task_id": {"type": "string"}, "trace_id": {"type": "string"}, "codex_thread_id": {"type": "string"}, "artifact_id": {"type": "string"}}, ["task_id"])},
]

ORCHESTRA_HEALTH_PATHS = {
    "teable": "/api/health",
    "litellm": "/health/liveliness",
    "opensandbox": "/health",
    "codex": "/healthz",
}


def tools() -> list[dict[str, Any]]:
    if PROFILE == "all":
        return COMMON_TOOLS + CLOUD_TOOLS + INFRA_TOOLS + TENANT_TOOLS + TENANT_INFRA_TOOLS + ORCHESTRA_TOOLS
    if PROFILE == "admin":
        base = [tool for tool in TENANT_INFRA_TOOLS if tool["name"] in TENANT_ADMIN_NAMES] + [tool for tool in TENANT_BYOC_TOOLS if tool["name"] in TENANT_ADMIN_NAMES]
        return base + (DYNAMIC_SKILL_ADMIN_TOOLS if DYNAMIC_SKILL_ADMIN_URL else [])
    if PROFILE == "tenant":
        base = [tool for tool in TENANT_INFRA_TOOLS if tool["name"] in TENANT_CONSUMER_NAMES]
        byoc = [tool for tool in TENANT_BYOC_TOOLS if tool["name"] in {"byoc_cluster_register", "byoc_registration_list", "byoc_connection_list", "byoc_connection_revoke"}]
        harbor_tools = [tool for tool in HARBOR_TENANT_TOOLS if TENANT_CONTROL_URL or tool["name"] != "tenant_human_access_issue"]
        return base + harbor_tools + GRAFANA_TENANT_TOOLS + byoc + TENANT_CLAIM_TOOLS + TENANT_KUBERNETES_TOOLS + ARTCHAIS_CLUSTER_TOOLS
    return COMMON_TOOLS + {"cloud": CLOUD_TOOLS, "infra": INFRA_TOOLS, "orchestra": ORCHESTRA_TOOLS}.get(PROFILE, [])


def harbor_admin_client() -> HarborClient:
    username = os.getenv("HARBOR_ADMIN_USERNAME", "")
    password = os.getenv("HARBOR_ADMIN_PASSWORD", "")
    if not username or not password:
        username = kubernetes_secret_value("ai-operations", "cluster-infra-harbor", "username")
        password = kubernetes_secret_value("ai-operations", "cluster-infra-harbor", "password")
    return HarborClient(HARBOR_URL, username, password)


def kubernetes_secret_value(namespace: str, name: str, key: str) -> str:
    """Read a server-held Secret without routing its value through operation logs or MCP output."""
    if not all(re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", item) for item in (namespace, name, key)):
        raise ValueError("invalid Kubernetes Secret reference")
    command = ["kubectl", "--kubeconfig", str(KUBECONFIG_DIR / "re8ch.yaml"), "--namespace", namespace, "get", "secret", name, "-o", f"jsonpath={{.data.{key}}}"]
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False)
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError(f"credential reference is unavailable: {namespace}/{name}:{key}")
    try:
        return base64.b64decode(result.stdout, validate=True).decode()
    finally:
        result = None


def grafana_request(path: str, *, organization_id: int | None = None) -> Any:
    token = os.getenv("GRAFANA_API_TOKEN", "")
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    else:
        username = kubernetes_secret_value("qianwen-ops", "panel-grafana-admin-recovery", "username")
        password = kubernetes_secret_value("qianwen-ops", "panel-grafana-admin-recovery", "password")
        headers["Authorization"] = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    if organization_id:
        headers["X-Grafana-Org-Id"] = str(organization_id)
    request = urllib.request.Request(GRAFANA_URL.rstrip("/") + path, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def tenant_grafana_client(tenant: str, *, administrative: bool = False) -> TenantGrafanaClient:
    config = grafana_tenant_config(tenant)
    if administrative:
        username = os.getenv("GRAFANA_ADMIN_USERNAME", "")
        password = os.getenv("GRAFANA_ADMIN_PASSWORD", "")
        if not username or not password:
            username = kubernetes_secret_value("qianwen-ops", "panel-grafana-admin-recovery", "username")
            password = kubernetes_secret_value("qianwen-ops", "panel-grafana-admin-recovery", "password")
        authorization = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    else:
        token = os.getenv(config.get("tokenEnv") or ("GRAFANA_TENANT_TOKEN_" + tenant.upper().replace("-", "_")), "")
        if not token:
            if not config.get("namespace") or not config.get("tokenSecret"):
                raise RuntimeError("tenant Grafana credential reference is unavailable")
            token = kubernetes_secret_value(config["namespace"], config["tokenSecret"], "token")
        authorization = "Bearer " + token
    return TenantGrafanaClient(GRAFANA_URL, authorization, int(config["orgId"]))


def tenant_grafana_datasources(client: TenantGrafanaClient) -> list[dict[str, Any]]:
    rows = client.request("GET", "/api/datasources")
    return [row for row in rows if row.get("uid") and datasource_capability(row)["queryKinds"]]


def sanitized_grafana_inventory() -> dict[str, Any]:
    health = grafana_request("/api/health")
    organizations = grafana_request("/api/orgs")
    folders = grafana_request("/api/folders?limit=1000")
    dashboards = grafana_request("/api/search?type=dash-db&limit=5000")
    datasources = grafana_request("/api/datasources")
    return {
        "health": {key: health.get(key) for key in ("database", "version", "commit")},
        "organizations": [{key: item.get(key) for key in ("id", "name")} for item in organizations],
        "folders": [{key: item.get(key) for key in ("id", "uid", "title", "url")} for item in folders],
        "dashboards": [{key: item.get(key) for key in ("id", "uid", "title", "folderUid", "folderTitle", "url")} for item in dashboards],
        "datasources": [{key: item.get(key) for key in ("id", "uid", "name", "type", "access", "isDefault", "readOnly")} for item in datasources],
        "credentialMaterialReturned": False,
    }


def credential_store() -> KubernetesCredentialStore:
    kubeconfig = str(KUBECONFIG_DIR / "re8ch.yaml") if (KUBECONFIG_DIR / "re8ch.yaml").exists() else None
    return KubernetesCredentialStore(CREDENTIAL_NAMESPACE, kubeconfig=kubeconfig)


def redemption_registry() -> RedemptionRegistry:
    return RedemptionRegistry(REGISTRY_PATH, os.getenv("PUBLIC_ORIGIN", "https://tools.re8ch.com"))


def tenant_catalog() -> dict[str, dict[str, Any]]:
    if not HARBOR_TENANTS_PATH.exists():
        return {}
    return json.loads(HARBOR_TENANTS_PATH.read_text()).get("tenants", {})


_TENANT_SERVICE_STORE: ServiceStore | None = None


def tenant_service_store() -> ServiceStore:
    global _TENANT_SERVICE_STORE
    if _TENANT_SERVICE_STORE is None:
        _TENANT_SERVICE_STORE = ServiceStore(TENANT_SERVICE_DB)
    return _TENANT_SERVICE_STORE


def require_tenant_service_class(service_class: str) -> None:
    if service_class not in {item["serviceClass"] for item in service_catalog()}:
        raise PermissionError("service class is not published")


LIVE_SERVICE_CLASSES = {"network.among-clusters.v1", "database.postgresql.shared.v1", "registry.harbor.v1", "registry.oci.harbor.v1", "observability.grafana.v1", "observability.stack.v1", "integration.mcp.managed.v1", "integration.mcp.byoc.v1", "application.ledger.v1", "application.agent-rendering.v1", "integration.github.enterprise-governance.v1", "infrastructure.ssh-broker.v1", "ai.model-gateway.v1", "collaboration.stalwart.v1", "sandbox.runtime.v1"}


def no_live_service_provisioner(service_class: str) -> None:
    if service_class in {"storage.volume.v1", "compute.workload.v1"}:
        raise ServiceError("service class has no live service-instance provisioner; use tenant_claim_plan and tenant_claim_create for this capability")
    raise ServiceError("service class has no live provisioner; discover currently executable operations with tenant_self_service_capabilities")


def normalized_service_spec(value: dict[str, Any]) -> dict[str, Any]:
    spec = dict(value)
    if "plan" in spec:
        if "planRef" in spec and spec["planRef"] != spec["plan"]:
            raise ValueError("plan and planRef must match")
        spec["planRef"] = spec.pop("plan")
    return spec


def legacy_intent_only(item: dict[str, Any]) -> dict[str, Any]:
    return {**item, "fulfillmentState": "legacy-intent-only", "provisioned": False}


def provider_bindings(instances: list[dict[str, Any]], tenant: str, resource_ref: str | None = None) -> list[dict[str, Any]]:
    bindings = []
    providers = {"registry.harbor.v1": "harbor", "observability.grafana.v1": "grafana", "ai.model-gateway.v1": "litellm"}
    for instance in instances:
        meta, spec, status = (instance.get(key) or {} for key in ("metadata", "spec", "status"))
        name, uid = meta.get("name"), meta.get("uid")
        service_class = spec.get("serviceClass")
        ref = f"service://{tenant}/{name}"
        if (service_class == "sandbox.runtime.v1" and spec.get("tenantRef") == tenant and name and uid
                and status.get("phase") == "Ready" and (not resource_ref or resource_ref == ref)
                and str((status.get("access") or {}).get("accessRef", "")).startswith(f"capability://cubesandbox/{tenant}/")
                and ("generation" not in meta or status.get("observedGeneration") == meta["generation"])):
            bindings.append({"bindingRef": f"binding://{tenant}/provider/{uid}", "resourceRef": ref,
                             "bindingType": "runtime:cubesandbox", "accessRef": status["access"]["accessRef"],
                             "serviceClass": service_class, "source": "provider-status", "state": "Ready",
                             "revocable": False, "revokeWith": "service_instance_suspend",
                             "credentialMaterialReturned": False})
            continue
        if (service_class == "database.postgresql.shared.v1" and tenant == "admin"
                and spec.get("tenantRef") == tenant and name == "postgresql-shared" and uid
                and status.get("phase") == "Ready"
                and (not resource_ref or resource_ref == ref)
                and (status.get("access") or {}).get("accessRef") == "capability://postgres-admin/admin/pg-re8ch"):
            bindings.append({"bindingRef": f"binding://{tenant}/provider/{uid}", "resourceRef": ref,
                             "bindingType": "access:broker-reference",
                             "accessRef": "capability://postgres-admin/admin/pg-re8ch",
                             "serviceClass": service_class, "source": "provider-status", "state": "Ready",
                             "revocable": False, "revokeWith": "service_instance_suspend",
                             "credentialMaterialReturned": False})
            continue
        if (service_class == "infrastructure.ssh-broker.v1" and tenant == "admin"
                and spec.get("tenantRef") == tenant and name == "ssh-broker" and uid
                and status.get("phase") == "Ready" and (not resource_ref or resource_ref == ref)
                and (status.get("access") or {}).get("accessRef") == "capability://ssh-broker/admin/default"):
            bindings.append({"bindingRef": f"binding://{tenant}/provider/{uid}", "resourceRef": ref,
                             "bindingType": "access:broker-reference", "accessRef": "capability://ssh-broker/admin/default",
                             "serviceClass": service_class, "source": "provider-status", "state": "Ready",
                             "revocable": False, "revokeWith": "service_instance_suspend",
                             "credentialMaterialReturned": False})
            continue
        provider = providers.get(service_class)
        credential_ref = (status.get("access") or {}).get("robotCredentialRef") if service_class == "registry.harbor.v1" else None
        credential_ref = credential_ref or ((status.get("access") or {}).get("accessRef") if service_class == "ai.model-gateway.v1" else None)
        credential_ref = credential_ref or status.get("humanCredentialRef")
        if (spec.get("tenantRef") != tenant or not provider or not name or not uid
                or status.get("phase") != "Ready" or resource_ref and resource_ref != ref
                or not isinstance(credential_ref, str)
                or not credential_ref.startswith(f"credential://{provider}/{tenant}/")
                or "generation" in meta and status.get("observedGeneration") != meta["generation"]):
            continue
        bindings.append({"bindingRef": f"binding://{tenant}/provider/{uid}", "resourceRef": ref,
                         "bindingType": "access:broker-reference", "accessRef": credential_ref,
                         "serviceClass": service_class, "source": "provider-status", "state": "Ready",
                         "revocable": False, "revokeWith": "service_instance_suspend",
                         "credentialMaterialReturned": False})
    return bindings


def service_bindings(tenant: str, resource_ref: str | None = None) -> list[dict[str, Any]]:
    legacy = tenant_service_store().bindings(tenant, resource_ref)
    controlled = tenant_control_request("/v1/services", tenant).get("items", [])
    return legacy + provider_bindings(controlled, tenant, resource_ref)


def tenant_catalog_for_profile(tenant: str, grants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    active = {grant.get("consumableRef") for grant in grants if grant.get("lifecycle") == "Active"}
    return [item for item in service_catalog()
            if item["serviceClass"] in LIVE_SERVICE_CLASSES
            and item["serviceClass"] in active
            and (item["serviceClass"] != "network.among-clusters.v1" or tenant == "artchais")]


def mcp_resource_definitions(identity: dict[str, Any]) -> list[dict[str, Any]]:
    """List authorized resource descriptors without fetching their contents."""
    tenant = authenticated_tenant(identity)
    records = [
        (f"re8ch://tenant/{tenant}/catalog", "Service catalog", lambda: {"services": tenant_catalog_for_profile(tenant, authenticated_tenant_grants(identity)), "pricingIncluded": False}),
    ]
    if PROFILE == "admin":
        records.extend([
            ("re8ch://admin/tenants", "Tenants", lambda: {"tenants": tenant_control_request("/v1/tenants", tenant, caller="admin").get("items", [])}),
            ("re8ch://admin/byoc/registrations", "BYOC registrations", lambda: {"registrations": tenant_service_store().registrations()}),
            ("re8ch://admin/byoc/connections", "BYOC connections", lambda: {"connections": tenant_service_store().connections()}),
        ])
    else:
        records.extend([
            (f"re8ch://tenant/{tenant}/instances", "Service instances", lambda: {"instances": [legacy_intent_only(item) for item in tenant_service_store().list(tenant)] + tenant_control_request("/v1/services", tenant).get("items", [])}),
            (f"re8ch://tenant/{tenant}/bindings", "Consumption bindings", lambda: {"bindings": service_bindings(tenant)}),
            (f"re8ch://tenant/{tenant}/service-usage", "Unpriced service usage summary", lambda: tenant_service_store().usage_summary(tenant, None)),
            (f"re8ch://tenant/{tenant}/claims", "Tenant resource claims", lambda: tenant_control_request("/v1/claims", tenant)),
            (f"re8ch://tenant/{tenant}/usage", "Unpriced tenant claim showback", lambda: tenant_claim_usage_summary(tenant)),
            (f"re8ch://tenant/{tenant}/grafana/capabilities", "Grafana capabilities", grafana_capabilities),
            (f"re8ch://tenant/{tenant}/byoc/registrations", "BYOC registrations", lambda: {"registrations": tenant_service_store().registrations(tenant)}),
            (f"re8ch://tenant/{tenant}/byoc/connections", "BYOC connections", lambda: {"connections": tenant_service_store().connections(tenant)}),
        ])
    return [{"uri": uri, "name": name, "mimeType": "application/json", "get_value": get_value} for uri, name, get_value in records]


def resources_list(identity: dict[str, Any], cursor: str | None) -> dict[str, Any]:
    # ToolHive validates every backend by completing the MCP handshake and
    # listing resources with the backend service credential.  That credential
    # proves the caller is the in-cluster vMCP, but deliberately carries no
    # end-user TenantIdentityBinding.  Returning an empty inventory keeps the
    # health check non-privileged; tenant-scoped reads and every tool call still
    # require the authenticated end-user identity on the direct tenant route.
    if PROFILE == "tenant" and identity.get("auth_type") == "service":
        return {"resources": []}
    page_size = max(1, min(int(os.getenv("MCP_RESOURCE_PAGE_SIZE", "50")), 200))
    try:
        offset = int(cursor or "0")
    except ValueError as exc:
        raise ValueError("invalid resource cursor") from exc
    records = mcp_resource_definitions(identity)
    if offset < 0 or offset > len(records):
        raise ValueError("invalid resource cursor")
    page = records[offset:offset + page_size]
    result: dict[str, Any] = {"resources": [{key: item[key] for key in ("uri", "name", "mimeType")} for item in page]}
    if offset + page_size < len(records):
        result["nextCursor"] = str(offset + page_size)
    return result


def resources_read(identity: dict[str, Any], uri: str) -> dict[str, Any]:
    transient = re.fullmatch(r"re8ch://tenant/([^/]+)/grafana/results/(gr_[a-f0-9]+)", uri)
    if transient:
        tenant = authenticated_tenant(identity)
        if transient.group(1) != tenant:
            raise PermissionError("resource is not visible to the authenticated tenant")
        value = GRAFANA_RESULTS.get(tenant, transient.group(2))
        if isinstance(value, dict) and isinstance(value.get("blob"), (bytes, bytearray)):
            return {"contents": [{"uri": uri, "mimeType": value.get("mimeType", "application/octet-stream"), "blob": base64.b64encode(value["blob"]).decode()}]}
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(value, ensure_ascii=False, separators=(",", ":"))}]}
    match = next((item for item in mcp_resource_definitions(identity) if item["uri"] == uri), None)
    if not match:
        raise PermissionError("resource is not visible to the authenticated tenant")
    return {"contents": [{"uri": uri, "mimeType": match["mimeType"], "text": json.dumps(match["get_value"](), ensure_ascii=False, separators=(",", ":"))}]}


def authenticated_tenant_context(identity: dict[str, Any]) -> dict[str, str]:
    if identity.get("auth_type") == "supabase" and PROFILE == "tenant":
        selected = str(identity.get("requested_tenant") or "")
        token = identity.get("_supabase_access_token")
        if not token or not TENANT_CONTROL_URL or not TENANT_CLAIM_SERVICE_TOKEN:
            raise PermissionError("select an active tenant")
        request = urllib.request.Request(
            TENANT_CONTROL_URL + "/v1/resolve-supabase",
            data=json.dumps({"tenantRef": selected, "accessToken": token}).encode(), method="POST",
            headers={"Content-Type": "application/json", "X-Tenant-Caller": "tenant", "X-Tenant-Service-Token": TENANT_CLAIM_SERVICE_TOKEN},
        )
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                resolved = json.load(response)
        except urllib.error.HTTPError as exc:
            raise PermissionError("identity is not an active member of the selected tenant") from exc
        except (urllib.error.URLError, ValueError) as exc:
            raise RuntimeError("tenant authorizer is unavailable") from exc
        tenant_ref = resolved.get("tenantRef")
        if (not isinstance(tenant_ref, str) or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", tenant_ref)
                or tenant_ref == "admin" or (selected and tenant_ref != selected)
                or resolved.get("role") not in {"viewer", "operator", "admin"}
                or not resolved.get("defaultNamespace")):
            raise RuntimeError("tenant authorizer returned an invalid context")
        return resolved
    groups = {str(group) for group in identity.get("groups") or []}
    subject = str(identity.get("subject") or "").strip()
    issuer = str(identity.get("issuer") or "https://auth.re8ch.com").rstrip("/")
    if TENANT_CONTROL_URL and subject:
        default_group = next((group.removeprefix("re8ch:default-tenant:") for group in groups if group.startswith("re8ch:default-tenant:")), "")
        payload = json.dumps({
            "issuer": issuer,
            "subjectHash": "sha256:" + hashlib.sha256(f"{issuer}\n{subject}".encode()).hexdigest(),
            "groups": sorted(groups),
            "tenantRef": str(identity.get("requested_tenant") or ""),
            "defaultTenant": str(identity.get("tenant") or default_group),
        }).encode()
        request = urllib.request.Request(TENANT_CONTROL_URL + "/v1/resolve", data=payload, method="POST", headers={"Content-Type": "application/json", "X-Tenant-Caller": PROFILE})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                resolved = json.load(response)
                tenant = str(resolved.get("tenantRef") or "")
                role = str(resolved.get("role") or "viewer")
            if tenant:
                if PROFILE == "admin" and (tenant != "admin" or "re8ch:tenant-admins" not in groups):
                    raise PermissionError("admin runtime requires the protected admin tenant and group")
                namespace = str(resolved.get("defaultNamespace") or resolved.get("runtimeNamespaceRef") or "")
                if not namespace:
                    raise RuntimeError("tenant runtime namespace is unavailable")
                return {"tenantRef": tenant, "role": role, "defaultNamespace": namespace, "runtimeNamespaceRef": namespace}
        except urllib.error.HTTPError as exc:
            raise PermissionError("identity is not bound to an active tenant") from exc
        except (urllib.error.URLError, ValueError) as exc:
            raise RuntimeError("tenant authorizer is unavailable") from exc
    raise PermissionError("issuer and subject must resolve through TenantIdentityBinding")


def authenticated_tenant(identity: dict[str, Any]) -> str:
    return authenticated_tenant_context(identity)["tenantRef"]


def authenticated_tenant_operator(identity: dict[str, Any]) -> str:
    context = authenticated_tenant_context(identity)
    if context["role"] not in {"operator", "admin"}:
        raise PermissionError("an operator tenant role is required")
    return context["tenantRef"]


def authenticated_tenant_grants(identity: dict[str, Any]) -> list[dict[str, Any]]:
    context = authenticated_tenant_context(identity)
    tenant, role = context["tenantRef"], context["role"]
    response = tenant_control_request("/v1/capabilities", tenant)
    if response.get("tenantRef") != tenant or not isinstance(response.get("grants"), list):
        raise RuntimeError("tenant grant discovery returned an invalid scope")
    return [{"name": grant.get("name"), "consumableRef": grant.get("consumableRef"),
             "roleRef": grant.get("roleRef"), "lifecycle": grant.get("lifecycle"),
             "canRequest": grant.get("lifecycle") == "Active" and
                           (role == "admin" or role == "operator" and grant.get("roleRef") != "admin")}
            for grant in response["grants"] if isinstance(grant, dict) and grant.get("consumableRef")]


def require_published_tenant_grant(identity: dict[str, Any], capability: str) -> None:
    if not any(grant["consumableRef"] == capability and grant["canRequest"]
               for grant in authenticated_tenant_grants(identity)):
        raise PermissionError("active tenant grant and role are required for this capability")


def validate_tenant_kubernetes_object(obj: dict[str, Any], namespace: str) -> None:
    kind = str(obj.get("kind") or "")
    metadata = obj.get("metadata") or {}
    if metadata.get("namespace") not in (None, "", namespace):
        raise PermissionError("object namespace is outside the authenticated tenant")
    if kind == "RoleBinding":
        for subject in obj.get("subjects") or []:
            if subject.get("kind") == "ServiceAccount" and subject.get("namespace") not in (None, "", namespace):
                raise PermissionError("cross-namespace service account binding is denied")
        if (obj.get("roleRef") or {}).get("kind") != "Role":
            raise PermissionError("binding ClusterRoles through the tenant publication is denied")
    if kind == "Service":
        service = obj.get("spec") or {}
        if service.get("type") not in (None, "", "ClusterIP"):
            raise PermissionError("public or external service types require the shared PublicEdge service")
        if service.get("externalIPs"):
            raise PermissionError("Service externalIPs bypass the shared PublicEdge service")
    pod_spec = obj.get("spec") or {}
    if kind == "CronJob":
        pod_spec = pod_spec.get("jobTemplate", {}).get("spec", {}).get("template", {}).get("spec", {})
    elif kind in {"Deployment", "StatefulSet", "DaemonSet", "Job"}:
        pod_spec = pod_spec.get("template", {}).get("spec", {})
    if any(pod_spec.get(field) for field in ("hostNetwork", "hostPID", "hostIPC")):
        raise PermissionError("host namespaces are denied")
    if any("hostPath" in volume for volume in pod_spec.get("volumes", [])):
        raise PermissionError("hostPath volumes are denied")
    for container in pod_spec.get("containers", []) + pod_spec.get("initContainers", []):
        security = container.get("securityContext") or {}
        if security.get("privileged") or security.get("allowPrivilegeEscalation") is True:
            raise PermissionError("privileged containers are denied")
        if any(port.get("hostPort") not in (None, 0) for port in container.get("ports", [])):
            raise PermissionError("hostPort bypasses the shared PublicEdge service")


def label_native_metered_object(obj: dict[str, Any], tenant: str, namespace: str) -> dict[str, Any]:
    """Attach stable tenant/resource identity to native workload and PVC requests."""
    value = json.loads(json.dumps(obj))
    kind = value["kind"]
    if kind not in {"PersistentVolumeClaim", "Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}:
        return value
    name = str(value.get("metadata", {}).get("name") or "")
    if not name:
        raise PermissionError("metered native resources require metadata.name")
    resource_ref = hashlib.sha256(f"{tenant}/{namespace}/{kind}/{name}".encode()).hexdigest()[:32]
    labels = {"tenant": tenant, "resource_ref": resource_ref, "tenancy.re8ch.com/tenant": tenant, "birfucate.re8ch.com/metered": "true"}
    value.setdefault("metadata", {}).setdefault("labels", {}).update(labels)
    if kind != "PersistentVolumeClaim":
        if kind == "CronJob":
            template = value.setdefault("spec", {}).setdefault("jobTemplate", {}).setdefault("spec", {}).setdefault("template", {})
        else:
            template = value.setdefault("spec", {}).setdefault("template", {})
        template.setdefault("metadata", {}).setdefault("labels", {}).update(labels)
    return value


def call_tenant_kubernetes_tool(name: str, args: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
    context = authenticated_tenant_context(identity)
    role = context["role"]
    tenant = context["tenantRef"]
    if name == "tenant_namespace_list":
        value = tenant_control_request("/v1/namespaces", tenant)
        return {"tenantRef": tenant, **value}
    if role not in {"operator", "admin"} and name != "tenant_kubernetes_get":
        raise PermissionError("operator or admin role is required")
    if name == "tenant_namespace_create":
        namespace = valid_kubernetes_name(str(args["namespace"]))
        request = {"namespaceName": namespace}
        if "ttlSeconds" in args:
            request["ttlSeconds"] = args["ttlSeconds"]
        return tenant_control_request("/v1/namespaces", tenant, request)
    if name == "tenant_namespace_delete":
        namespace = valid_kubernetes_name(str(args["namespace"]))
        preview = {"tenantRef": tenant, "namespace": namespace, "deleted": False}
        if not args.get("apply"):
            return preview
        return {**preview, "deleted": True, "operation": tenant_control_request("/v1/namespaces/" + urllib.parse.quote(namespace, safe=""), tenant, method="DELETE")}
    namespace = valid_kubernetes_name(str(args.get("namespace") or context.get("defaultNamespace") or context["runtimeNamespaceRef"]))
    owned = tenant_control_request("/v1/namespaces", tenant).get("items", [])
    ready_namespaces = set()
    for item in owned:
        spec = item.get("spec", {})
        if spec.get("tenantRef") != tenant or spec.get("operation") != "EnsurePresent" or item.get("status", {}).get("phase") != "Ready":
            continue
        expires_at = spec.get("expiresAt")
        if expires_at:
            try:
                if datetime.fromisoformat(expires_at.replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                    continue
            except (TypeError, ValueError):
                continue
        ready_namespaces.add(spec.get("namespaceName"))
    if namespace not in ready_namespaces:
        raise PermissionError("namespace is not a Ready namespace owned by the authenticated tenant")
    if name == "tenant_kubernetes_get":
        kind = str(args["kind"]).lower()
        if kind == "databasecredential":
            require_published_tenant_grant(identity, "database.postgresql.shared.v1")
            argv = ["kubectl", "--namespace", namespace, "get", "secrets", "-l",
                    "re8ch.com/secret-purpose=postgres-credentials,re8ch.com/tenant=" + namespace,
                    "-o", "go-template=" + DATABASE_BINDING_TEMPLATE]
            if args.get("name"):
                argv += ["--field-selector", "metadata.name=" + valid_kubernetes_name(str(args["name"]))]
            result = command_result(argv, None, 120)
            if result["exit_code"] != 0:
                raise PermissionError(result.get("stderr") or "database credential metadata is unavailable")
            return parse_tenant_database_bindings(result.get("stdout") or "", tenant, namespace)
        if kind not in TENANT_KUBERNETES_READ_KINDS:
            raise PermissionError("kind is not in the non-secret tenant read allowlist")
        argv = ["kubectl", "--namespace", namespace, "get", kind]
        if args.get("name"):
            argv.append(valid_kubernetes_name(str(args["name"])))
        argv += ["-o", "json"]
        return {"tenantRef": context["tenantRef"], "namespace": namespace, "role": role, **command_result(argv, None, 120)}
    if role not in {"operator", "admin"}:
        raise PermissionError("operator or admin role is required")
    if name == "tenant_kubernetes_apply":
        obj = args["object"]
        if not isinstance(obj, dict) or (str(obj.get("apiVersion") or ""), str(obj.get("kind") or "")) not in TENANT_KUBERNETES_KINDS:
            raise PermissionError("object kind is not in the tenant workload allowlist")
        metadata = obj.get("metadata") or {}
        validate_tenant_kubernetes_object(obj, namespace)
        obj = label_native_metered_object({**obj, "metadata": {**metadata, "namespace": namespace}}, tenant, namespace)
        preview = {"tenantRef": context["tenantRef"], "namespace": namespace, "role": role, "applied": False, "object": obj}
        if not args.get("apply"):
            return preview
        result = command_result(["kubectl", "--namespace", namespace, "apply", "--server-side", "--field-manager=re8ch-tenant-api", "-f", "-", "-o", "json"], json.dumps(obj, separators=(",", ":")), 180)
        if result["exit_code"] != 0:
            raise PermissionError(result["stderr"] or "tenant Kubernetes apply was denied")
        return {**preview, "applied": True, "result": result}
    kind = str(args["kind"]).lower()
    if kind not in TENANT_KUBERNETES_READ_KINDS or kind not in {allowed_kind.lower() for _, allowed_kind in TENANT_KUBERNETES_KINDS}:
        raise PermissionError("kind is not in the tenant workload allowlist")
    resource_name = valid_kubernetes_name(str(args["name"]))
    preview = {"tenantRef": context["tenantRef"], "namespace": namespace, "role": role, "deleted": False, "kind": kind, "name": resource_name}
    if not args.get("apply"):
        return preview
    result = command_result(["kubectl", "--namespace", namespace, "delete", kind, resource_name, "-o", "name"], None, 120)
    if result["exit_code"] != 0:
        raise PermissionError(result["stderr"] or "tenant Kubernetes delete was denied")
    return {**preview, "deleted": True, "result": result}

def tenant_control_request(path: str, tenant: str, payload: dict[str, Any] | None = None, method: str | None = None, caller: str = "tenant") -> dict[str, Any]:
    if not TENANT_CONTROL_URL:
        raise RuntimeError("tenant claim controller is unavailable")
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(
        TENANT_CONTROL_URL + path,
        data=body,
        method=method or ("POST" if body is not None else "GET"),
        headers={"Accept": "application/json", "Content-Type": "application/json", "X-Tenant-Caller": caller, "X-Tenant-Ref": tenant, "X-Tenant-Service-Token": TENANT_CLAIM_SERVICE_TOKEN},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            detail = json.load(exc).get("error")
        except Exception:
            detail = f"tenant claim controller returned HTTP {exc.code}"
        if exc.code in {401, 403}:
            raise PermissionError(detail) from None
        raise ValueError(detail) from None


def require_ready_human_credential(tenant: str, reference: str) -> None:
    provider, ref_tenant, _ = credential_store().parse_provider_reference(reference)
    if ref_tenant != tenant:
        raise PermissionError("cross-tenant credential reference denied")
    service_class = {"harbor": "registry.harbor.v1", "grafana": "observability.grafana.v1"}[provider]
    instances = tenant_control_request("/v1/services", tenant).get("items", [])
    if not any(item.get("spec", {}).get("serviceClass") == service_class
               and item.get("spec", {}).get("lifecycle") == "Requested"
               and item.get("status", {}).get("phase") == "Ready"
               and item.get("status", {}).get("humanCredentialRef") == reference
               for item in instances):
        raise PermissionError("human credential has no ready tenant service instance")


def tenant_claim_usage_summary(tenant: str, claim_name: str | None = None) -> dict[str, Any]:
    result = tenant_control_request("/v1/claims" + ("/" + urllib.parse.quote(claim_name, safe="") if claim_name else ""), tenant)
    values = [result] if claim_name else result.get("items", [])
    rows = []
    store = tenant_service_store()
    for value in values:
        spec, status = value.get("spec", {}), value.get("status", {})
        params = spec.get("parameters", {})
        row = {"claimName": value.get("metadata", {}).get("name"), "claimUid": value.get("metadata", {}).get("uid"), "capability": spec.get("capability"), "phase": status.get("phase"), "expiresAt": status.get("expiresAt")}
        if spec.get("capability") == "storage.volume.v1":
            row["requested"] = {"storageGiB": params.get("sizeGiB")}
        else:
            row["requested"] = {"pods": params.get("replicas", params.get("parallelism", 1)), **params.get("resources", {}), "publicEndpoints": 1 if params.get("exposure", {}).get("enabled") else 0}
        if row["claimUid"]:
            usage = store.usage_summary(tenant, row["claimUid"])
            row["usage"] = {"totals": usage["totals"], "eventCount": usage["eventCount"],
                            "latestObservedAt": usage.get("latestObservedAt")}
            row["usageState"] = "observed" if usage["eventCount"] else "pending-observation"
        rows.append(row)
    services = []
    if not claim_name:
        for value in tenant_control_request("/v1/services", tenant).get("items", []):
            spec, status, meta = value.get("spec", {}), value.get("status", {}), value.get("metadata", {})
            resource_ref = f"service://{tenant}/{meta.get('name')}"
            usage = store.usage_summary(tenant, resource_ref)
            services.append({"instanceName": meta.get("name"), "instanceUid": meta.get("uid"),
                             "resourceRef": resource_ref, "serviceClass": spec.get("serviceClass"),
                             "phase": status.get("phase"),
                             "usage": {"totals": usage["totals"], "eventCount": usage["eventCount"],
                                       "latestObservedAt": usage.get("latestObservedAt")},
                             "usageState": "observed" if usage["eventCount"] else "pending-observation"})
    observed = any(row.get("usage", {}).get("eventCount") for row in rows + services)
    return {"tenantRef": tenant, "claims": rows, "serviceInstances": services,
            "pricingApplied": False, "accountingPosted": False, "meteringSource": "birfucate",
            "usageState": "accepted-events" if observed else "pending-observation"}


def readiness() -> tuple[bool, dict[str, str]]:
    checks = {}
    try:
        with tenant_service_store().connect() as db:
            db.execute("SELECT 1").fetchone()
        checks["stateStore"] = "ok"
    except Exception:
        checks["stateStore"] = "failed"
    targets = {"auth": AUTH_DISCOVERY_URL}
    if TENANT_CONTROL_URL:
        targets["tenantAuthorizer"] = TENANT_CONTROL_URL + "/readyz"
    if PROFILE == "tenant": targets["supplyChain"] = SUPPLY_CHAIN_URL.rstrip("/") + "/healthz"
    if PROFILE == "tenant" and not TENANT_CLAIM_SERVICE_TOKEN:
        checks["claimServiceCredential"] = "failed"
    for name, url in targets.items():
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=3) as response:
                checks[name] = "ok" if response.status < 400 else "failed"
        except Exception:
            checks[name] = "failed"
    required = {name: value for name, value in checks.items() if name != "supplyChain" or SUPPLY_CHAIN_REQUIRED}
    return all(value == "ok" for value in required.values()), checks


def tenant_client(tenant: str, reference: str) -> tuple[HarborClient, str]:
    material = credential_store().get(reference, tenant)
    project = material.get("project", tenant)
    return HarborClient(HARBOR_URL, material.get("username", ""), material.get("password", "")), project


def supply_chain_client() -> SupplyChainClient:
    return SupplyChainClient(SUPPLY_CHAIN_URL, os.getenv("HARBOR_SUPPLY_CHAIN_TOKEN", ""))


def github_source_issuer() -> GitHubSourceIssuer:
    if not GITHUB_SOURCE_POLICY_PATH.exists():
        raise RuntimeError("GitHub source authorization policy is unavailable")
    policy = json.loads(GITHUB_SOURCE_POLICY_PATH.read_text())
    return GitHubSourceIssuer(
        os.getenv("GITHUB_SOURCE_APP_ID", ""),
        os.getenv("GITHUB_SOURCE_PRIVATE_KEY", ""),
        policy,
    )


def github_source_store() -> GitHubSourceCredentialStore:
    kubeconfig = str(KUBECONFIG_DIR / "re8ch.yaml") if (KUBECONFIG_DIR / "re8ch.yaml").exists() else None
    return GitHubSourceCredentialStore(CREDENTIAL_NAMESPACE, kubeconfig=kubeconfig)


def github_source_audit() -> SourceCredentialAudit:
    return SourceCredentialAudit(REGISTRY_PATH)


def litellm_get(path: str, authenticated: bool = True) -> dict[str, Any]:
    base = os.getenv("LITELLM_BASE_URL", "http://litellm.llm-gateway.svc.cluster.local:4000").rstrip("/")
    headers = {"Accept": "application/json"}
    if authenticated:
        token = os.getenv("LITELLM_API_TOKEN", "")
        if not token:
            raise ValueError("litellm-api credential is not configured")
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, method="GET", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return {"status": response.status, "body": response.read(MAX_OUTPUT).decode(errors="replace")}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "body": exc.read(MAX_OUTPUT).decode(errors="replace")}


def kubectl_json(argv: list[str], timeout: int = 120) -> dict[str, Any]:
    command = ["kubectl", "--kubeconfig", str(KUBECONFIG_DIR / "re8ch.yaml"), *argv, "-o", "json"]
    result = command_result(command, None, timeout)
    if result["exit_code"] != 0:
        return result
    try:
        return {"operation_id": result["operation_id"], "items": json.loads(result["stdout"]).get("items", [])}
    except (ValueError, AttributeError):
        return {**result, "parse_error": "Kubernetes response was not a list"}


def kubectl_object(argv: list[str], timeout: int = 120) -> tuple[dict[str, Any], str]:
    command = ["kubectl", "--kubeconfig", str(KUBECONFIG_DIR / "re8ch.yaml"), *argv, "-o", "json"]
    result = command_result(command, None, timeout)
    if result["exit_code"] != 0:
        raise ValueError(result["stderr"] or "kubectl failed")
    return json.loads(result["stdout"]), result["operation_id"]


def kubectl_patch(argv: list[str], payload: dict[str, Any]) -> dict[str, Any]:
    command = ["kubectl", "--kubeconfig", str(KUBECONFIG_DIR / "re8ch.yaml"), *argv,
               "--type=merge", "--patch", json.dumps(payload, separators=(",", ":")), "-o", "json"]
    result = command_result(command, None, 120)
    if result["exit_code"] != 0:
        raise ValueError(result["stderr"] or "kubectl patch failed")
    return {"operation_id": result["operation_id"], "object": json.loads(result["stdout"])}


ARTC_READ_RESOURCES = {
    "namespaces", "nodes", "pods", "pods/log", "services", "endpoints", "events",
    "persistentvolumeclaims", "deployments", "statefulsets", "daemonsets", "replicasets",
    "jobs", "cronjobs", "ingresses", "httproutes", "networkpolicies", "storageclasses",
}
ARTC_APPLY_KINDS = {
    ("v1", "Service"), ("v1", "PersistentVolumeClaim"),
    ("apps/v1", "Deployment"), ("apps/v1", "StatefulSet"),
    ("batch/v1", "Job"), ("batch/v1", "CronJob"),
    ("networking.k8s.io/v1", "Ingress"), ("networking.k8s.io/v1", "NetworkPolicy"),
    ("gateway.networking.k8s.io/v1", "HTTPRoute"),
}
ARTC_ADMIN_DENIED = {
    "secret", "secrets", "serviceaccounts/token", "exec", "attach", "cp", "debug",
    "proxy", "port-forward", "auth", "config", "certificate", "token",
    "raw",
}
ARTC_SENSITIVE_FIELDS = {"secret", "password", "token", "privatekey", "clientsecret", "apikey", "stringdata"}


def artc_kubeconfig(role: str) -> Path:
    selected = role if role in {"viewer", "operator", "admin"} else "viewer"
    path = KUBECONFIG_DIR / f"artc-{selected}.yaml"
    if not path.is_file():
        raise RuntimeError(f"artc {selected} access grant is unavailable")
    return path


def artc_identity(identity: dict[str, Any]) -> dict[str, str]:
    context = authenticated_tenant_context(identity)
    if context["tenantRef"] != ARTCHAIS_TENANT_REF:
        raise PermissionError("this publication is restricted to the Artchais tenant")
    return context


def valid_kubernetes_name(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", value) or len(value) > 253:
        raise ValueError("invalid Kubernetes name")
    return value


def contains_sensitive_field(value: Any) -> bool:
    if isinstance(value, dict):
        return any(str(key).lower().replace("_", "") in ARTC_SENSITIVE_FIELDS or contains_sensitive_field(item) for key, item in value.items())
    if isinstance(value, list):
        return any(contains_sensitive_field(item) for item in value)
    return False


def forbidden_admin_argv(values: list[str], stdin: str | None) -> bool:
    lowered = [value.lower() for value in values]
    words = {part for value in lowered for part in re.split(r"[./=,:]+", value.lstrip("-")) if part}
    forbidden_flags = ("kubeconfig", "client-key", "client-certificate", "certificate-authority", "--token", "--server", "--as")
    if words & ARTC_ADMIN_DENIED or "secret" in words or "secrets" in words:
        return True
    if any(any(flag in value for flag in forbidden_flags) for value in lowered):
        return True
    if stdin and re.search(r"(?i)(kind\s*:\s*secret|stringData\s*:|client-key-data|token\s*:|password\s*:)", stdin):
        return True
    return False


def call_artc_cluster_tool(name: str, args: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
    context = artc_identity(identity)
    role = context["role"]
    if name == "artc_kubernetes_read":
        resource = str(args["resource"]).lower()
        if resource not in ARTC_READ_RESOURCES:
            raise PermissionError("resource is not in the non-secret read allowlist")
        argv = ["kubectl", "--kubeconfig", str(artc_kubeconfig(role))]
        namespace = str(args.get("namespace") or "")
        if namespace:
            argv += ["--namespace", valid_kubernetes_name(namespace)]
        argv += ["get", resource]
        if args.get("name"):
            argv.append(valid_kubernetes_name(str(args["name"])))
        argv += ["-o", "json"]
        return {"tenantRef": context["tenantRef"], "role": role, **command_result(argv, None, 120)}
    if name == "artc_kubernetes_apply":
        if role not in {"operator", "admin"}:
            raise PermissionError("operator or admin role is required")
        obj = args["object"]
        if (str(obj.get("apiVersion") or ""), str(obj.get("kind") or "")) not in ARTC_APPLY_KINDS:
            raise PermissionError("object kind is not in the Artchais workload allowlist")
        metadata = obj.get("metadata") or {}
        if metadata.get("namespace") not in (None, "", ARTCHAIS_TENANT_REF):
            raise PermissionError("objects must target the Artchais namespace")
        obj = {**obj, "metadata": {**metadata, "namespace": ARTCHAIS_TENANT_REF}}
        if contains_sensitive_field(obj):
            raise PermissionError("inline credential and Secret fields are denied")
        preview = {"tenantRef": context["tenantRef"], "role": role, "applied": False, "object": obj}
        if not args.get("apply"):
            return preview
        argv = ["kubectl", "--kubeconfig", str(artc_kubeconfig(role)), "--namespace", ARTCHAIS_TENANT_REF, "apply", "-f", "-", "-o", "json"]
        return {**preview, "applied": True, "result": command_result(argv, json.dumps(obj, separators=(",", ":")), 180)}
    if name == "artc_kubernetes_admin":
        if role != "admin":
            raise PermissionError("admin role is required")
        values = args["argv"]
        if not isinstance(values, list) or not values or any(not isinstance(value, str) or not value or len(value) > 1024 for value in values):
            raise ValueError("argv must contain bounded non-empty strings")
        if forbidden_admin_argv(values, args.get("stdin")):
            raise PermissionError("credential export, Secret access, interactive pod access and proxy commands are denied")
        preview = {"tenantRef": context["tenantRef"], "role": role, "applied": False, "argv": values}
        if not args.get("apply"):
            return preview
        result = command_result(["kubectl", "--kubeconfig", str(artc_kubeconfig("admin")), *values], args.get("stdin"), int(args.get("timeout_seconds", 300)))
        return {**preview, "applied": True, "result": result}
    raise ValueError("unknown Artchais cluster tool")


def mutation_preview(resource: str, before: Any, after: Any, apply: bool, rollback: Any) -> dict[str, Any]:
    return {"resource": resource, "applied": apply, "before": before, "after": after, "rollback": rollback,
            "safety": "explicit apply=true required; inputs are allowlisted and bounded"}


def valid_dns_label(value: str) -> str:
    value = value.strip().lower().rstrip(".")
    if len(value) > 253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", value):
        raise ValueError("invalid DNS name")
    return value


def configmap_json_status(namespace: str, selector: str) -> dict[str, Any]:
    result = kubectl_json(["--namespace", namespace, "get", "configmaps", "--selector", selector])
    statuses = []
    for item in result.get("items", []):
        raw = (item.get("data") or {}).get("status.json")
        if not raw:
            continue
        try:
            statuses.append(json.loads(raw))
        except ValueError:
            statuses.append({"name": item.get("metadata", {}).get("name"), "valid": False})
    return {"operation_id": result.get("operation_id"), "count": len(statuses), "statuses": statuses}


def helm_app_status(namespace: str, release: str, selectors: list[str]) -> dict[str, Any]:
    releases = kubectl_json(["--namespace", namespace, "get", "secrets", "--selector", f"owner=helm,name={release}"])
    workloads = []
    for selector in selectors:
        value = kubectl_json(["--namespace", namespace, "get", "deployments,statefulsets,daemonsets", "--selector", selector])
        for item in value.get("items", []):
            status = item.get("status") or {}
            workloads.append({
                "kind": item.get("kind"), "name": item.get("metadata", {}).get("name"),
                "desired": status.get("replicas", status.get("desiredNumberScheduled", 0)),
                "ready": status.get("readyReplicas", status.get("numberReady", 0)),
                "available": status.get("availableReplicas", status.get("numberAvailable", 0)),
            })
    revisions = [{"name": x.get("metadata", {}).get("name"), "version": x.get("metadata", {}).get("labels", {}).get("version"), "status": x.get("metadata", {}).get("labels", {}).get("status")} for x in releases.get("items", [])]
    return {"namespace": namespace, "release": release, "revisions": revisions, "workloads": workloads}


def ssh_argv(node: dict[str, Any], command: str) -> list[str]:
    return ["ssh", "-F", SSH_CONFIG, "--", node["target"], command]


def byoc_ssh_argv(node: dict[str, Any], command: str) -> list[str]:
    return ["ssh", "-F", SSH_CONFIG, "-o", "StrictHostKeyChecking=yes", "-o",
            f"UserKnownHostsFile={BYOC_KNOWN_HOSTS}", "-o", "HostKeyAlgorithms=ssh-ed25519",
            "--", node["target"], command]


def capsule_ssh_argv(node: dict[str, Any], command: str) -> list[str]:
    return ["ssh", "-F", SSH_CONFIG, "-i", SSH_IDENTITY_FILE, "-o", "IdentitiesOnly=yes",
            "-o", "BatchMode=yes", "--", node["target"], command]


def call_grafana_tenant_tool(name: str, args: dict[str, Any], identity: dict[str, Any]) -> Any:
    tenant = authenticated_tenant(identity)
    operation_id = "op_" + uuid.uuid4().hex
    if name == "grafana_capability_list":
        return {"operationId": operation_id, "tenantRef": tenant, **grafana_capabilities()}
    if name == "grafana_capability_get":
        return {"operationId": operation_id, "tenantRef": tenant, **grafana_capability(args["capability_id"])}
    client = tenant_grafana_client(tenant)
    datasources = tenant_grafana_datasources(client)
    if name == "grafana_datasource_list":
        return {"operationId": operation_id, "tenantRef": tenant, "datasources": [datasource_capability(row) for row in datasources]}
    if name == "grafana_datasource_get":
        row = next((row for row in datasources if row.get("uid") == args["datasource_uid"]), None)
        if not row:
            raise PermissionError("datasource is not visible to the authenticated tenant")
        return {"operationId": operation_id, "tenantRef": tenant, "datasource": datasource_capability(row)}
    if name == "grafana_query":
        return {"operationId": operation_id, "tenantRef": tenant, **execute_grafana_query(client, tenant, args["spec"], datasources)}
    if name in {"grafana_analyze", "grafana_indicators"}:
        series = args.get("series")
        if not series and args.get("result_ref"):
            series = frames_to_series(GRAFANA_RESULTS.get(tenant, args["result_ref"]))
        if not series and args.get("values"):
            series = {"input": args["values"]}
        if not series:
            raise ExplorationError("numeric series or result_ref is required")
        if name == "grafana_analyze":
            result = analyze_series(series, args.get("pipeline") or [])
        else:
            if len(series) != 1:
                raise ExplorationError("grafana_indicators requires exactly one numeric series")
            result = {"indicators": calculate_grafana_indicators(next(iter(series.values())), args["indicators"])}
        ref = GRAFANA_RESULTS.put(tenant, result)
        return {"operationId": operation_id, "tenantRef": tenant, "resultRef": ref, "resultUri": f"re8ch://tenant/{tenant}/grafana/results/{ref}", **result}
    if name == "grafana_correlate":
        if args.get("datasource_uid"):
            if not any(row.get("uid") == args["datasource_uid"] for row in datasources):
                raise PermissionError("datasource is not visible to the authenticated tenant")
            encoded = urllib.parse.quote(args["datasource_uid"], safe="")
            rows = client.request("GET", f"/api/datasources/uid/{encoded}/correlations")
            keys = ("uid", "label", "description", "type", "targetUID", "config")
            return {"operationId": operation_id, "tenantRef": tenant, "nativeCorrelations": [{key: row.get(key) for key in keys} for row in rows]}
        left, right = args.get("left") or [], args.get("right") or []
        if len(left) != len(right) or len(left) < 2:
            raise ExplorationError("left and right must have the same length of at least two")
        method = args.get("method", "pearson")
        rows = lag_correlations([float(x) for x in left], [float(x) for x in right], method, int(args.get("max_lag", 0)))
        best = max((row for row in rows if row["coefficient"] is not None), key=lambda row: abs(row["coefficient"]), default=None)
        return {"operationId": operation_id, "tenantRef": tenant, "method": method, "correlations": rows, "best": best, "warning": "Correlation does not imply causation."}
    admin = tenant_grafana_client(tenant, administrative=True)
    if name == "grafana_render":
        dashboard_uid = args.get("dashboard_uid")
        temporary_uid = None
        if args.get("dashboard"):
            temporary_uid = "mcp-render-" + uuid.uuid4().hex[:20]
            dashboard = dict(args["dashboard"])
            dashboard.update({"uid": temporary_uid, "tags": sorted(set(dashboard.get("tags") or []) | {"re8ch-ai-ephemeral", f"tenant:{tenant}"})})
            admin.request("POST", "/api/dashboards/db", {"dashboard": dashboard, "folderUid": "", "overwrite": False, "message": "Ephemeral tenant MCP render"})
            dashboard_uid = temporary_uid
        if not dashboard_uid:
            raise ExplorationError("dashboard_uid or dashboard is required")
        query = urllib.parse.urlencode({"panelId": args["panel_id"], "from": args.get("from", "now-1h"), "to": args.get("to", "now"), "width": args.get("width", 1000), "height": args.get("height", 500), "tz": "UTC"})
        uid = urllib.parse.quote(str(dashboard_uid), safe="")
        try:
            image = admin.request("GET", f"/render/d-solo/{uid}?{query}", timeout=60, raw=True)
        finally:
            if temporary_uid:
                admin.request("DELETE", f"/api/dashboards/uid/{temporary_uid}")
        ref = GRAFANA_RESULTS.put(tenant, {"blob": image, "mimeType": "image/png", "queryHash": stable_hash(args)})
        return {"operationId": operation_id, "tenantRef": tenant, "imageRef": f"re8ch://tenant/{tenant}/grafana/results/{ref}", "mimeType": "image/png", "expiresInSeconds": 900}
    if name == "grafana_exploration_save":
        dashboard = dict(args["dashboard"])
        dashboard.setdefault("uid", "ai-" + hashlib.sha256(f"{tenant}:{args['idempotency_key']}".encode()).hexdigest()[:24])
        dashboard["tags"] = sorted(set(dashboard.get("tags") or []) | {"re8ch-ai-exploration", f"tenant:{tenant}"})
        if dashboard.get("uid"):
            encoded = urllib.parse.quote(str(dashboard["uid"]), safe="")
            try:
                current = admin.request("GET", f"/api/dashboards/uid/{encoded}")
            except ExplorationError:
                current = None
            current_tags = set(((current or {}).get("dashboard") or {}).get("tags") or [])
            if current and {"re8ch-ai-exploration", f"tenant:{tenant}"} - current_tags:
                raise PermissionError("a provisioned or non-exploration dashboard cannot be overwritten")
        folder_uid = f"ai-explorations-{tenant}"
        try:
            admin.request("GET", f"/api/folders/{folder_uid}")
        except ExplorationError:
            admin.request("POST", "/api/folders", {"uid": folder_uid, "title": "AI Explorations"})
        saved = admin.request("POST", "/api/dashboards/db", {"dashboard": dashboard, "folderUid": folder_uid, "overwrite": True, "message": args.get("message", "Saved by tenant observability MCP")})
        return {"operationId": operation_id, "tenantRef": tenant, "dashboardUid": saved.get("uid"), "url": saved.get("url"), "idempotencyKey": args["idempotency_key"], "queryHash": stable_hash(dashboard)}
    uid = urllib.parse.quote(args["dashboard_uid"], safe="")
    existing = admin.request("GET", f"/api/dashboards/uid/{uid}")
    tags = set((existing.get("dashboard") or {}).get("tags") or [])
    if {"re8ch-ai-exploration", f"tenant:{tenant}"} - tags:
        raise PermissionError("only tenant-owned AI exploration dashboards may be deleted")
    deleted = admin.request("DELETE", f"/api/dashboards/uid/{uid}")
    return {"operationId": operation_id, "tenantRef": tenant, "deleted": True, "title": deleted.get("title")}


def dynamic_skill_admin_call(name: str, args: dict[str, Any], identity: dict[str, Any]) -> Any:
    if PROFILE != "admin" or not DYNAMIC_SKILL_ADMIN_URL or not SERVICE_API_TOKEN:
        raise PermissionError("dynamic skill administration is unavailable")
    subject = str(identity.get("subject") or identity.get("sub") or "")
    if not subject:
        raise PermissionError("authenticated admin subject required")
    action = name.removeprefix("dynamic_skill_")
    payload = {"action": action}
    if action == "publish":
        payload.update(targetTenant=args["target_tenant"], name=args["name"], description=args["description"], workflow=args["workflow"])
    elif action == "review":
        payload.update(skillRef=args["skill_ref"], publish=args["publish"])
    elif action == "revoke":
        payload["skillRef"] = args["skill_ref"]
    request = urllib.request.Request(
        DYNAMIC_SKILL_ADMIN_URL,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Authorization": "Bearer " + SERVICE_API_TOKEN, "X-RE8CH-Admin-Subject": subject,
                 "Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"dynamic skill administration returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("dynamic skill administration is unavailable") from exc


def byoc_link_status(tenant_ref: str, peer_name: str) -> dict[str, Any]:
    status = {}
    for resource, key in (("peer", "peer"), ("authenticatedlink", "authenticatedLink")):
        result = command_result(["kubectl", "--kubeconfig", str(KUBECONFIG_DIR / "re8ch.yaml"),
                                 "-n", tenant_ref, "get", resource, peer_name, "-o", "json"], None, 20)
        if result["exit_code"]:
            status[key] = "Unknown"
            continue
        try:
            item = json.loads(result["stdout"])
            ready = any(condition.get("type") == "Ready" and condition.get("status") == "True"
                        for condition in item.get("status", {}).get("conditions", []))
            status[key] = "Ready" if ready else "Present"
        except ValueError:
            status[key] = "Unknown"
    return status


def call_byoc_ssh_enroll(args: dict[str, Any]) -> dict[str, Any]:
    tenant_ref = ServiceStore.validate_tenant_ref(args["tenant_ref"])
    endpoint = resolve_byoc_endpoint(args["ssh_ref"], tenant_ref)
    store = tenant_service_store()
    phase = args["phase"]
    if phase == "status":
        current = store.ssh_enrollment(tenant_ref, args["idempotency_key"])
        status = dict(current.get("status") or {})
        try:
            probe = byoc_probe(endpoint)
            status.update(byoc_agent_health(probe, endpoint["byoc"]["clusterID"]))
            status["ssh"] = "Ready"
        except (ServiceError, subprocess.SubprocessError, OSError):
            status["ssh"] = "Degraded"
        status.update(byoc_link_status(tenant_ref, f"re8ch-{endpoint['byoc']['clusterID']}"))
        state = current["state"]
        if status["ssh"] == "Degraded" and status.get("authenticatedLink") != "Ready":
            state = "Degraded"
        return {"enrollmentRef": current["enrollment_ref"], "tenantRef": tenant_ref,
                "sshRef": args["ssh_ref"], "state": state,
                "registrationRef": current.get("registration_ref"),
                "connectionRef": current.get("connection_ref"), "status": status,
                "credentialMaterialReturned": False}

    probe = byoc_probe(endpoint)
    byoc = endpoint["byoc"]
    if probe["cluster"]["uid"] != byoc["clusterUID"]:
        raise ServiceError("Kubernetes cluster UID does not match reviewed endpoint")
    health = byoc_agent_health(probe, byoc["clusterID"])
    action = "adopt" if health["agent"] == "Ready" else ("repair" if probe["amongClusters"]["agents"] else "install")
    plan = {
        "tenantRef": tenant_ref, "sshRef": args["ssh_ref"], "ssh": probe["ssh"],
        "cluster": {**probe["cluster"], "region": byoc["regionRef"],
                    "capacity": probe["cluster"].get("capacity", byoc.get("capacity", {}))},
        "amongClusters": {**health, "identitySecret": {"namespace": "among-clusters",
                                                        **probe["amongClusters"].get("identitySecret", {})}},
        "actions": [action, "register-or-adopt", "approve", "reconcile-identity", "verify-link"],
        "quota": {"connectionLimit": int(byoc.get("connectionLimit", 1)), "decision": "allowed"},
        "ownership": {"tenantRef": tenant_ref, "clusterID": byoc["clusterID"]},
        "artifacts": {"chart": f"{BYOC_AGENT_CHART}@{BYOC_AGENT_CHART_DIGEST}",
                      "signatureRequired": True, "image": BYOC_AGENT_IMAGE},
        "rollback": ["retain connection evidence", "mark Degraded", "restore SSH and reconcile"],
        "credentialMaterialReturned": False,
    }
    reviewed = store.save_ssh_enrollment_plan(plan, args["idempotency_key"])
    if phase == "plan":
        return reviewed
    if phase != "execute":
        raise ServiceError("phase must be plan, execute or status")
    if not args.get("plan_hash"):
        raise ServiceError("execute requires planHash")
    current = store.ssh_enrollment(tenant_ref, args["idempotency_key"])
    if current["state"] == "Ready":
        return call_byoc_ssh_enroll({**args, "phase": "status"})
    if reviewed["planHash"] != args["plan_hash"]:
        raise ServiceError("planHash does not match the reviewed plan")

    bootstrap_token = secrets.token_urlsafe(32)
    bootstrap_ref = f"bootstrap://{tenant_ref}/{uuid.uuid4().hex}"
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    store.begin_ssh_enrollment(tenant_ref, args["idempotency_key"], args["plan_hash"],
                               probe["ssh"]["hostFingerprint"], probe["cluster"]["uid"],
                               "sha256:" + hashlib.sha256(bootstrap_token.encode()).hexdigest(),
                               bootstrap_ref, expires)
    if action != "adopt":
        reconcile_byoc_agent(endpoint, bootstrap_token, bootstrap_ref)
        for attempt in range(6):
            verified = byoc_probe(endpoint)
            health = byoc_agent_health(verified, byoc["clusterID"])
            if health["agent"] == "Ready":
                break
            if attempt < 5:
                time.sleep(5)
        if health["agent"] != "Ready":
            raise ServiceError("AmongClusters agent did not become Ready after reconciliation")
    registration = store.adopt_cluster(tenant_ref, probe["cluster"]["uid"], byoc["regionRef"],
                                       probe["cluster"]["issuer"], probe["cluster"]["caPublicKeyDigest"],
                                       ["among-clusters", "kubernetes-api"])
    connection = store.approve_cluster_idempotent(registration["registrationRef"])
    status = {**health, **byoc_link_status(tenant_ref, f"re8ch-{byoc['clusterID']}"),
              "ssh": "Ready", "bootstrapCredential": "Consumed"}
    return store.complete_ssh_enrollment(current["enrollment_ref"], registration["registrationRef"],
                                         connection["connectionRef"], status)


def call_tool(name: str, args: dict[str, Any], identity: dict[str, Any]) -> Any:
    if name not in {tool["name"] for tool in tools()}:
        raise PermissionError("tool is not published in this profile")
    if PROFILE == "admin" and name in {tool["name"] for tool in DYNAMIC_SKILL_ADMIN_TOOLS}:
        return dynamic_skill_admin_call(name, args, identity)
    if PROFILE == "tenant" and name in {tool["name"] for tool in ARTCHAIS_CLUSTER_TOOLS}:
        return call_artc_cluster_tool(name, args, identity)
    if PROFILE == "tenant" and name in {tool["name"] for tool in TENANT_KUBERNETES_TOOLS}:
        return call_tenant_kubernetes_tool(name, args, identity)
    if PROFILE == "tenant" and name in {tool["name"] for tool in GRAFANA_TENANT_TOOLS}:
        return call_grafana_tenant_tool(name, args, identity)
    if PROFILE == "tenant" and name in {tool["name"] for tool in TENANT_CLAIM_TOOLS}:
        tenant = authenticated_tenant(identity)
        if name == "tenant_capabilities_list":
            return {"tenantRef": tenant, "capabilities": [
                {"name": "kubernetes.namespace.v1", "access": "native", "approvalRequired": False, "imagePolicy": "tenant-selected", "interfaces": ["Kubernetes API", "Helm", "GitOps"]},
                {"name": "compute.workload.v1", "access": "optional-managed-claim", "kinds": ["Job", "Deployment"], "resources": ["cpu", "memory", "ephemeralStorage"], "publicExposure": "shared-service-opt-in", "imagePolicy": "managed claims use the optional supply-chain policy", "ttl": {"required": True, "renewable": True, "minimumSeconds": 300, "maximumSeconds": 2592000}},
                {"name": "storage.volume.v1", "plans": ["rbd", "cephfs"], "lifecycle": "independent-retained", "ttl": {"required": True, "renewable": True, "minimumSeconds": 300, "maximumSeconds": 2592000}},
            ], "grantedConsumables": authenticated_tenant_grants(identity), "requiresApproval": False, "operationalReadiness": readiness()[1], "pricingIncluded": False}
        if name == "tenant_claim_plan":
            require_published_tenant_grant(identity, (args["claim"].get("spec") or {}).get("capability", ""))
            return tenant_control_request("/v1/claims/plan", tenant, {"claim": args["claim"]})
        if name == "tenant_claim_create":
            require_published_tenant_grant(identity, (args["claim"].get("spec") or {}).get("capability", ""))
            return tenant_control_request("/v1/claims", tenant, {"claim": args["claim"], "claimHash": args["claim_hash"]})
        if name == "tenant_claim_get":
            return tenant_control_request("/v1/claims/" + urllib.parse.quote(args["name"], safe=""), tenant)
        if name == "tenant_claim_list":
            return tenant_control_request("/v1/claims", tenant)
        if name == "tenant_claim_update":
            return tenant_control_request("/v1/claims/" + urllib.parse.quote(args["name"], safe="") + "/update", tenant, {"claim": args["claim"], "claimHash": args["claim_hash"], "idempotencyKey": args["idempotency_key"]})
        if name == "tenant_claim_renew":
            return tenant_control_request("/v1/claims/" + urllib.parse.quote(args["name"], safe="") + "/renew", tenant, {"ttlSeconds": args["ttl_seconds"], "idempotencyKey": args["idempotency_key"]})
        if name == "tenant_claim_cancel":
            return tenant_control_request("/v1/claims/" + urllib.parse.quote(args["name"], safe="") + "/cancel", tenant, {"idempotencyKey": args["idempotency_key"]})
        return tenant_claim_usage_summary(tenant, args.get("claim_name"))
    if name == "activate_device":
        if identity.get("auth_type") != "dex":
            raise PermissionError("device activation requires a live Dex access token")
        meta, token = registry().activate(identity["subject"], identity["groups"], args.get("public_key"))
        return {**meta, "device_token": token, "token_expires": None, "deactivation_required": True}
    if name == "deactivate_device":
        return registry().deactivate(args["device_id"], identity["subject"])
    if name == "device_status":
        return registry().status(args["device_id"])
    if name == "operation_status":
        return OPERATIONS.get(args["operation_id"], {"operation_id": args["operation_id"], "status": "unknown"})

    if PROFILE in {"cloud", "all"}:
        if name == "cluster_contexts":
            return [{"name": p.stem, "kubeconfig_ref": str(p)} for p in sorted(KUBECONFIG_DIR.glob("*.yaml"))]
        if name == "nodes":
            return [{k: v for k, v in n.items() if k not in {"private_key", "password"}} for n in inventory()]
        if name == "credential_catalog":
            return credential_catalog()
        if name == "ops_capsule_create":
            return create_capsule(identity, args)
        if name == "ops_capsule_execute":
            return execute_capsule(identity, args["capsule"], args["signature"])
        if name == "ops_capsule_run":
            signed = create_capsule(identity, args)
            return execute_capsule(identity, signed["capsule"], signed["signature"])
        if name == "ops_capsule_status":
            return registry().capsule_status(args["capsule_id"], identity["subject"]) or {"capsule_id": args["capsule_id"], "status": "unknown"}
        if name == "kubectl_exec":
            context = args["context"]
            path = KUBECONFIG_DIR / f"{context}.yaml"
            if not path.exists() or "/" in context or ".." in context:
                raise ValueError("unknown context")
            argv = ["kubectl", "--kubeconfig", str(path)]
            if args.get("namespace"):
                argv += ["--namespace", args["namespace"]]
            argv += args["argv"]
            return command_result(argv, args.get("stdin"), int(args.get("timeout_seconds", 300)))
        if name == "ssh_exec":
            return command_result(ssh_argv(resolve_node(args["node"]), args["command"]), None, int(args.get("timeout_seconds", 300)))
        if name == "ssh_upload":
            data = base64.b64decode(args["data_base64"], validate=True)
            return command_result(ssh_argv(resolve_node(args["node"]), f"base64 -d > {shlex.quote(args['remote_path'])}"), base64.b64encode(data).decode(), 300)
        if name == "ssh_download":
            result = command_result(ssh_argv(resolve_node(args["node"]), f"base64 < {shlex.quote(args['remote_path'])}"), None, 300)
            if result["exit_code"] == 0:
                result["data_base64"] = "".join(result.pop("stdout").split())
            return result
        if name == "ssh_session_start":
            session_id = "ses_" + uuid.uuid4().hex
            proc = subprocess.Popen(ssh_argv(resolve_node(args["node"]), args["command"]), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            with SESSION_LOCK:
                SESSIONS[session_id] = proc
            return {"session_id": session_id, "pid": proc.pid, "status": "running"}
        if name == "ssh_session_write":
            with SESSION_LOCK:
                proc = SESSIONS.get(args["session_id"])
            if not proc or not proc.stdin:
                raise ValueError("unknown session")
            proc.stdin.write(base64.b64decode(args["data_base64"], validate=True)); proc.stdin.flush()
            return {"session_id": args["session_id"], "status": "written"}
        if name == "ssh_session_poll":
            with SESSION_LOCK:
                proc = SESSIONS.get(args["session_id"])
            if not proc:
                raise ValueError("unknown session")
            output = b""
            if proc.poll() is not None and proc.stdout:
                output = proc.stdout.read(MAX_OUTPUT)
            return {"session_id": args["session_id"], "running": proc.poll() is None, "exit_code": proc.poll(), "output": output.decode(errors="replace")}
        if name == "ssh_session_terminate":
            with SESSION_LOCK:
                proc = SESSIONS.pop(args["session_id"], None)
            if not proc:
                raise ValueError("unknown session")
            proc.terminate()
            return {"session_id": args["session_id"], "status": "terminated"}

    if PROFILE in {"infra", "all"}:
        if name == "grafana_inventory":
            return sanitized_grafana_inventory()
        if name == "grafana_organization_get":
            org_id = int(args["organization_id"])
            organization = grafana_request(f"/api/orgs/{org_id}")
            users = grafana_request(f"/api/orgs/{org_id}/users")
            return {
                "organization": {key: organization.get(key) for key in ("id", "name", "address")},
                "users": [{key: item.get(key) for key in ("orgId", "userId", "email", "login", "role")} for item in users],
                "credentialMaterialReturned": False,
            }
        if name == "kubernetes_workload_inventory":
            namespace = args.get("namespace")
            command = ["get", "deployments,statefulsets,daemonsets,jobs,cronjobs"]
            command += ["--namespace", namespace] if namespace else ["--all-namespaces"]
            result = kubectl_json(command)
            workloads = []
            for item in result.get("items", []):
                meta, status = item.get("metadata") or {}, item.get("status") or {}
                workloads.append({
                    "apiVersion": item.get("apiVersion"), "kind": item.get("kind"), "namespace": meta.get("namespace"), "name": meta.get("name"),
                    "generation": meta.get("generation"), "desired": status.get("replicas", status.get("desiredNumberScheduled", 0)),
                    "ready": status.get("readyReplicas", status.get("numberReady", status.get("succeeded", 0))),
                    "conditions": [{key: condition.get(key) for key in ("type", "status", "reason", "lastTransitionTime")} for condition in status.get("conditions") or []],
                })
            return {"operation_id": result.get("operation_id"), "count": len(workloads), "workloads": workloads}
        if name == "kubernetes_recent_events":
            namespace = args.get("namespace")
            command = ["get", "events", "--field-selector", "type=Warning", "--sort-by=.lastTimestamp"]
            command += ["--namespace", namespace] if namespace else ["--all-namespaces"]
            result = kubectl_json(command)
            events = []
            for item in result.get("items", [])[-200:]:
                meta, involved = item.get("metadata") or {}, item.get("involvedObject") or {}
                events.append({"namespace": meta.get("namespace"), "reason": item.get("reason"), "message": item.get("message"), "count": item.get("count"), "lastTimestamp": item.get("lastTimestamp"), "object": {key: involved.get(key) for key in ("kind", "name", "namespace")}})
            return {"operation_id": result.get("operation_id"), "count": len(events), "events": events}
        if name in {"harbor_users", "harbor_projects", "harbor_robots", "harbor_repositories", "harbor_artifacts"}:
            client = harbor_admin_client()
            if name == "harbor_users":
                return {"users": client.users(), "credential_material_returned": False}
            if name == "harbor_projects":
                return {"projects": client.projects(), "credential_material_returned": False}
            if name == "harbor_robots":
                return {"robots": client.robots(), "credential_material_returned": False}
            if name == "harbor_repositories":
                return {"project": args["project"], "repositories": client.repositories(args["project"])}
            return {"project": args["project"], "repository": args["repository"], "artifacts": client.artifacts(args["project"], args["repository"])}
        if name == "harbor_tenant_reconcile":
            catalog = tenant_catalog()
            if args["tenant"] not in catalog:
                raise ValueError("tenant is not declared in the Harbor catalog")
            desired = desired_tenant(args["tenant"], catalog[args["tenant"]])
            client = harbor_admin_client()
            user = client.find_user(desired["username"])
            project = client.find_project(desired["project"])
            before = {"user": bool(user), "project": bool(project), "membership": "unknown"}
            after = {**desired, "project_private": True, "credential": "managed" if not user else "external/unmanaged"}
            result = mutation_preview(f"harbor/tenant/{args['tenant']}", before, after, bool(args.get("apply")), before)
            if not args.get("apply"):
                return result
            password = None
            if not project:
                client.create_project(desired["project"])
            if not user:
                password = secrets.token_urlsafe(32)
                client.create_user(desired["username"], desired["email"], password)
            changed_member = client.ensure_project_admin(desired["project"], desired["username"])
            result.update({"applied": True, "project_created": not bool(project), "user_created": not bool(user), "membership_changed": changed_member, "credential_material_returned": False})
            if password:
                reference = credential_store().put(args["tenant"], desired["project"], "human", {"username": desired["username"], "password": password, "project": desired["project"]})
                result["credential"] = redemption_registry().issue(reference, args["tenant"])
            else:
                result["credential_status"] = "external/unmanaged; use the HTTPS adoption flow"
            return result
        if name == "harbor_user_update":
            if "@" not in args["email"] or len(args["email"]) > 254 or not args["realname"].strip():
                raise ValueError("invalid Harbor user profile")
            result = mutation_preview(f"harbor/user/{args['user_id']}", None, {"email": args["email"], "realname": args["realname"]}, bool(args.get("apply")), "restore previous profile from Harbor audit state")
            if args.get("apply"):
                harbor_admin_client().update_user(args["user_id"], args["email"], args["realname"])
            return result
        if name in {"harbor_tenant_password_rotate", "harbor_tenant_adoption_create", "harbor_tenant_suspend"}:
            catalog = tenant_catalog()
            if args["tenant"] not in catalog:
                raise ValueError("tenant is not declared in the Harbor catalog")
            desired = desired_tenant(args["tenant"], catalog[args["tenant"]])
            client = harbor_admin_client()
            user = client.find_user(desired["username"])
            if not user:
                raise ValueError("tenant Harbor user does not exist")
            if name == "harbor_tenant_adoption_create":
                return {"tenant": args["tenant"], "username": desired["username"], **redemption_registry().issue_adoption(args["tenant"]), "credential_material_returned": False}
            if name == "harbor_tenant_password_rotate":
                result = mutation_preview(f"harbor/user/{desired['username']}/password", "managed-or-external", "rotated-to-broker", bool(args.get("apply")), "rotate again")
                if args.get("apply"):
                    password = secrets.token_urlsafe(32)
                    client.reset_user_password(int(user["user_id"]), password)
                    reference = credential_store().put(args["tenant"], desired["project"], "human", {"username": desired["username"], "password": password, "project": desired["project"]})
                    result.update({"applied": True, "credential": redemption_registry().issue(reference, args["tenant"]), "credential_material_returned": False})
                return result
            members = [member for member in client.project_members(desired["project"]) if (member.get("entity") or {}).get("entity_name") == desired["username"]]
            robots = [robot for robot in client.robots() if any(permission.get("namespace") == desired["project"] for permission in robot.get("permissions") or [])]
            result = mutation_preview(f"harbor/tenant/{args['tenant']}/suspension", {"memberships": len(members), "robots": len(robots)}, {"memberships": 0, "robots_disabled": len(robots), "images_deleted": False}, bool(args.get("apply")), "reconcile tenant membership and explicitly re-enable robots")
            if args.get("apply"):
                for member in members:
                    client.remove_project_member(desired["project"], int(member["id"]))
                for robot in robots:
                    client.disable_robot(int(robot["id"]), True)
            return result
        if name in {"harbor_project_member_remove", "harbor_robot_disable", "harbor_artifact_scan", "harbor_artifact_delete"}:
            client = harbor_admin_client()
            apply = bool(args.get("apply"))
            target = {key: value for key, value in args.items() if key != "apply"}
            result = mutation_preview(f"harbor/{name.removeprefix('harbor_')}", None, target, apply, "manual restore from Harbor audit state")
            if apply:
                if name == "harbor_project_member_remove":
                    client.remove_project_member(args["project"], args["member_id"])
                elif name == "harbor_robot_disable":
                    client.disable_robot(args["robot_id"], args["disabled"])
                elif name == "harbor_artifact_scan":
                    client.scan_artifact(args["project"], args["repository"], args["reference"])
                else:
                    client.delete_artifact(args["project"], args["repository"], args["reference"])
            return result
        if name == "mihomos_node_configure":
            node, op = kubectl_object(["get", "node", args["node"]])
            labels = dict((node.get("metadata") or {}).get("labels") or {})
            before = {k: labels.get(k) for k in ("networking.re8ch.com/geo", "networking.re8ch.com/mihomo-exit", "networking.re8ch.com/mihomo-exit-cn")}
            desired = {"networking.re8ch.com/geo": args["geo"]}
            desired["networking.re8ch.com/mihomo-exit"] = "enabled" if args["exit"] == "global" else None
            desired["networking.re8ch.com/mihomo-exit-cn"] = "enabled" if args["exit"] == "cn" else None
            response = mutation_preview(f"node/{args['node']}", before, desired, bool(args.get("apply")), before)
            response["operation_id"] = op
            if args.get("apply"):
                changed = kubectl_patch(["patch", "node", args["node"]], {"metadata": {"labels": desired}})
                response["operation_id"] = changed["operation_id"]
            return response
        if name == "mihomos_rule_configure":
            suffix = valid_dns_label(args["domain_suffix"])
            cm, op = kubectl_object(["--namespace", "egress-fabric", "get", "configmap", "mihomos-node-configs"])
            key = args["profile"] + ".yaml"
            before = (cm.get("data") or {}).get(key, "")
            rule = f"  - DOMAIN-SUFFIX,{suffix},{args['action']}"
            lines = [line for line in before.splitlines() if line.strip() != rule.strip()]
            if args.get("present", True):
                index = next((i for i, line in enumerate(lines) if line.strip().startswith("- MATCH,")), len(lines))
                lines.insert(index, rule)
            after = "\n".join(lines) + ("\n" if before.endswith("\n") else "")
            response = mutation_preview(f"configmap/egress-fabric/mihomos-node-configs:{key}", before, after, bool(args.get("apply")), before)
            response["operation_id"] = op
            if args.get("apply"):
                changed = kubectl_patch(["--namespace", "egress-fabric", "patch", "configmap", "mihomos-node-configs"], {"data": {key: after}})
                response["operation_id"] = changed["operation_id"]
            return response
        if name == "advanced_fabric_node_configure":
            fabric, op = kubectl_object(["get", "advancedfabric.networking.re8ch.com", "re8ch"])
            nodes = list((fabric.get("spec") or {}).get("nodes") or [])
            target = next((item for item in nodes if item.get("name") == args["node"]), None)
            if target is None:
                raise ValueError("unknown AdvancedFabric node")
            before = dict(target)
            if "uplink_mbps" in args:
                target["uplinkMbps"] = max(1, min(100000, int(args["uplink_mbps"])))
            if "monthly_traffic_limit_gib" in args:
                target["monthlyTrafficLimitGiB"] = max(1, min(10000000, int(args["monthly_traffic_limit_gib"])))
            response = mutation_preview("advancedfabric/re8ch", before, target, bool(args.get("apply")), before)
            response["operation_id"] = op
            if args.get("apply"):
                changed = kubectl_patch(["patch", "advancedfabric.networking.re8ch.com", "re8ch"], {"spec": {"nodes": nodes}})
                response["operation_id"] = changed["operation_id"]
            return response
        if name == "public_edge_candidate_configure":
            edge, op = kubectl_object(["get", "publicedge.networking.re8ch.com", args["candidate"]])
            before = dict(edge.get("spec") or {})
            desired = dict(before)
            mappings = {"capacity_mbps": "capacityMbps", "priority": "priority", "enabled": "enabled", "draining": "draining", "service_classes": "serviceClasses"}
            for source, destination in mappings.items():
                if source in args:
                    desired[destination] = args[source]
            response = mutation_preview(f"publicedge/{args['candidate']}", before, desired, bool(args.get("apply")), before)
            response["operation_id"] = op
            if args.get("apply"):
                changed = kubectl_patch(["patch", "publicedge.networking.re8ch.com", args["candidate"]], {"spec": desired})
                response["operation_id"] = changed["operation_id"]
            return response
        if name == "public_edge_service_configure":
            hostname = valid_dns_label(args["hostname"]) + "."
            service = valid_dns_label(args["service"])
            probe_path = args.get("probe_path", "/")
            if not probe_path.startswith("/") or ".." in probe_path:
                raise ValueError("probe_path must be an absolute safe path")
            ingress, _ = kubectl_object(["--namespace", args["publication_namespace"], "get", "ingress", args["publication_name"]])
            if (ingress.get("spec") or {}).get("ingressClassName") != "external-dns-only":
                raise ValueError("publication ingress must use ingressClassName external-dns-only")
            cm, op = kubectl_object(["--namespace", "regional-routing", "get", "configmap", "public-edge-manager"])
            services = json.loads((cm.get("data") or {}).get("SERVICES_JSON", "{}"))
            refs = json.loads((cm.get("data") or {}).get("PUBLICATION_REFS_JSON", "{}"))
            before = {"service": services.get(hostname), "publication": refs.get(service)}
            if args.get("present", True):
                services[hostname] = {"service": service, "class": args["service_class"], "probePath": probe_path}
                refs[service] = {"namespace": args["publication_namespace"], "name": args["publication_name"]}
            else:
                services.pop(hostname, None); refs.pop(service, None)
            after = {"service": services.get(hostname), "publication": refs.get(service)}
            response = mutation_preview("configmap/regional-routing/public-edge-manager", before, after, bool(args.get("apply")), before)
            response["operation_id"] = op
            if args.get("apply"):
                changed = kubectl_patch(["--namespace", "regional-routing", "patch", "configmap", "public-edge-manager"], {"data": {"SERVICES_JSON": json.dumps(services, separators=(",", ":")), "PUBLICATION_REFS_JSON": json.dumps(refs, separators=(",", ":"))}})
                response["operation_id"] = changed["operation_id"]
            return response
        if name == "public_edge_candidate_policy_configure":
            cm, op = kubectl_object(["--namespace", "regional-routing", "get", "configmap", "public-edge-manager"])
            mapping = {"capacity_weight": "CANDIDATE_CAPACITY_WEIGHT", "local_area_bonus": "CANDIDATE_LOCAL_AREA_BONUS", "priority_weight": "CANDIDATE_PRIORITY_WEIGHT", "latency_divisor_ms": "CANDIDATE_LATENCY_DIVISOR_MS", "latency_penalty_cap": "CANDIDATE_LATENCY_PENALTY_CAP", "local_node_bonus": "CANDIDATE_LOCAL_NODE_BONUS"}
            defaults = {"CANDIDATE_CAPACITY_WEIGHT": "10", "CANDIDATE_LOCAL_AREA_BONUS": "100000", "CANDIDATE_PRIORITY_WEIGHT": "1", "CANDIDATE_LATENCY_DIVISOR_MS": "20", "CANDIDATE_LATENCY_PENALTY_CAP": "50", "CANDIDATE_LOCAL_NODE_BONUS": "5"}
            before = {key: (cm.get("data") or {}).get(key, default) for key, default in defaults.items()}
            after = dict(before)
            for source, destination in mapping.items():
                if source in args:
                    after[destination] = str(args[source])
            response = mutation_preview("configmap/regional-routing/public-edge-manager", before, after, bool(args.get("apply")), before)
            response["operation_id"] = op
            if args.get("apply"):
                changed = kubectl_patch(["--namespace", "regional-routing", "patch", "configmap", "public-edge-manager"], {"data": after})
                response["operation_id"] = changed["operation_id"]
            return response
        if name in {"cilium_helm_app_configure", "rook_csi_app_configure"}:
            if name.startswith("cilium"):
                namespace, configmap = "kube-system", "cilium-config"
                value = "true" if args["value"] else "false"
            else:
                namespace, configmap = "rook-ceph", "rook-ceph-operator-config"
                value = args["value"]
                if args["key"] == "ROOK_LOG_LEVEL" and value not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
                    raise ValueError("invalid Rook log level")
                if args["key"] == "ROOK_ENABLE_DISCOVERY_DAEMON" and value not in {"true", "false"}:
                    raise ValueError("Rook discovery value must be true or false")
                if args["key"] == "ROOK_CEPH_COMMANDS_TIMEOUT_SECONDS" and not (value.isdigit() and 5 <= int(value) <= 300):
                    raise ValueError("Rook command timeout must be 5..300 seconds")
            cm, op = kubectl_object(["--namespace", namespace, "get", "configmap", configmap])
            before = (cm.get("data") or {}).get(args["key"])
            response = mutation_preview(f"configmap/{namespace}/{configmap}:{args['key']}", before, value, bool(args.get("apply")), before)
            response["operation_id"] = op
            response["activation"] = "configuration is persisted; workload rollout remains a separate deliberate operation"
            if args.get("apply"):
                changed = kubectl_patch(["--namespace", namespace, "patch", "configmap", configmap], {"data": {args["key"]: value}})
                response["operation_id"] = changed["operation_id"]
            return response
        if name == "mihomos_cluster_status":
            return configmap_json_status("egress-fabric", "app.kubernetes.io/component=mihomos-node-status")
        if name == "advanced_fabric_status":
            return configmap_json_status("kube-system", "networking.re8ch.com/node-status=true")
        if name == "public_edge_status":
            edges = kubectl_json(["get", "publicedges.networking.re8ch.com"])
            routes = kubectl_json(["get", "httproutes.gateway.networking.k8s.io", "--all-namespaces"])
            return {
                "candidates": [{"name": x.get("metadata", {}).get("name"), "spec": x.get("spec"), "conditions": (x.get("status") or {}).get("conditions", [])} for x in edges.get("items", [])],
                "routes": [{"namespace": x.get("metadata", {}).get("namespace"), "name": x.get("metadata", {}).get("name"), "hostnames": (x.get("spec") or {}).get("hostnames", []), "parents": (x.get("status") or {}).get("parents", [])} for x in routes.get("items", []) if (x.get("spec") or {}).get("hostnames")],
                "policy": "read-only; PublicEdge controllers remain DNS and routing authority",
            }
        if name == "cilium_helm_app_status":
            return helm_app_status("kube-system", "cilium", ["k8s-app=cilium", "name=cilium-operator"])
        if name == "rook_csi_app_status":
            return helm_app_status("rook-ceph", "rook-ceph", ["app=rook-ceph-operator", "app=csi-rbdplugin", "app=csi-cephfsplugin"])
        if name == "litellm_gateway_status":
            return {
                "service": "litellm",
                "liveness": litellm_get("/health/liveliness", authenticated=False),
                "readiness": litellm_get("/health/readiness", authenticated=False),
            }
        if name == "litellm_models":
            return {"service": "litellm", **litellm_get("/v1/models")}
        if name == "litellm_spend":
            return {"service": "litellm", **litellm_get("/global/spend")}
        domain = args.get("domain")
        exec_node = resolve_node(os.getenv("INFRA_EXEC_NODE", "r640"))
        routes = {
            "cilium": ("direct", "kubernetes-api"),
            "ceph": ("direct", "kubernetes-api/rook-toolbox"),
            "pigsty": ("indirect", "ops-capsule/ssh"),
            "harbor": ("direct", "service-api-proxy"),
            "grafana": ("direct", "service-api-proxy"),
            "github": ("direct", "github-native-connection"),
            "litellm": ("direct", "cluster-service-api"),
        }
        commands = {
            "cilium": ["kubectl", "--kubeconfig", str(KUBECONFIG_DIR / "re8ch.yaml"), "--namespace", "kube-system", "get", "pods", "-l", "k8s-app=cilium", "-o", "wide"],
            "ceph": ["kubectl", "--kubeconfig", str(KUBECONFIG_DIR / "re8ch.yaml"), "--namespace", "rook-ceph", "exec", "deploy/rook-ceph-tools", "--", "ceph", "status", "--format", "json"],
            "pigsty": ["pg_isready"],
            "harbor": ["curl", "-fsS", os.getenv("HARBOR_HEALTH_URL", "https://registry.re8ch.com/api/v2.0/health")],
            "grafana": ["curl", "-fsS", os.getenv("GRAFANA_HEALTH_URL", "https://grafana.service.re8ch.com/api/health")],
            "github": ["gh", "repo", "view", os.getenv("GITHUB_REPOSITORY", "re8ch/cloud-functions"), "--json", "nameWithOwner,defaultBranchRef"],
            "litellm": ["curl", "-fsS", os.getenv("LITELLM_BASE_URL", "http://litellm.llm-gateway.svc.cluster.local:4000") + "/health/readiness"],
        }
        if name == "infra_observe":
            interface_mode, transport = routes[domain]
            if domain in {"cilium", "ceph"}:
                result = command_result(commands[domain], None, 120)
            elif domain in {"harbor", "grafana", "litellm"}:
                result = command_result(commands[domain], None, 120)
            elif domain == "github":
                token = os.getenv("GH_TOKEN")
                if not token:
                    raise RuntimeError("credential reference is unavailable: github-native")
                remote = "GH_TOKEN=$(cat) " + shlex.join(commands[domain])
                result = command_result(ssh_argv(exec_node, remote), token, 120)
            else:
                result = command_result(ssh_argv(exec_node, shlex.join(commands[domain])), None, 120)
            return {"domain": domain, "interface_mode": interface_mode, "transport": transport, **result}
        if name == "infra_execute":
            if domain == "harbor":
                raise ValueError("harborctl compatibility transport is retired; use native harbor_* tools")
            prefix = {"cilium": ["cilium"], "ceph": ["ceph"], "pigsty": ["patronictl"], "harbor": ["harborctl"], "grafana": ["grafana-cli"], "github": ["gh"]}[domain]
            argv = args["argv"]
            if not argv or argv[0] != prefix[0]:
                raise ValueError(f"{domain} command must start with {prefix[0]}")
            if domain == "github":
                token = os.getenv("GH_TOKEN")
                if not token:
                    raise RuntimeError("credential reference is unavailable: github-native")
                remote = "GH_TOKEN=$(cat) " + shlex.join(argv)
                return command_result(ssh_argv(exec_node, remote), token, int(args.get("timeout_seconds", 600)))
            return command_result(ssh_argv(exec_node, shlex.join(argv)), args.get("stdin"), int(args.get("timeout_seconds", 600)))

    if PROFILE in {"tenant", "all"} and name in {tool["name"] for tool in TENANT_TOOLS}:
        if name == "harbor_tenant_browser_launch":
            credential_store().get(args["credential_ref"], args["tenant"])
            return {**redemption_registry().issue(args["credential_ref"], args["tenant"]), "purpose": "controlled-browser-login", "credential_material_returned": False}
        if name == "harbor_tenant_kubernetes_inject":
            preview = mutation_preview(f"secret/{args['tenant']}/{args['secret_name']}", None, {"type": "kubernetes.io/dockerconfigjson", "credential_material_returned": False}, bool(args.get("apply")), "delete generated Secret")
            if args.get("apply"):
                preview.update(credential_store().inject_dockerconfig(args["credential_ref"], args["tenant"], args["tenant"], args["secret_name"], urllib.parse.urlparse(HARBOR_URL).netloc))
            return preview
        client, project = tenant_client(args["tenant"], args["credential_ref"])
        if name == "harbor_tenant_repositories":
            return {"tenant": args["tenant"], "project": project, "repositories": client.repositories(project)}
        if name == "harbor_tenant_artifacts":
            return {"tenant": args["tenant"], "project": project, "repository": args["repository"], "artifacts": client.artifacts(project, args["repository"])}
        if name == "harbor_tenant_robot_create":
            preview = mutation_preview(f"harbor/{project}/robot/{args['name']}", None, {"permission": args["permission"], "duration_days": args.get("duration_days", 90)}, bool(args.get("apply")), "disable generated robot")
            if not args.get("apply"):
                return preview
            robot, token = client.create_robot(project, args["name"], args["permission"], int(args.get("duration_days", 90)))
            username = str(robot.get("name") or args["name"])
            reference = credential_store().put(args["tenant"], project, "robot", {"username": username, "password": token, "project": project})
            preview.update({"applied": True, "robot": robot, "credential": redemption_registry().issue(reference, args["tenant"]), "credential_material_returned": False})
            return preview
        preview = mutation_preview(f"harbor/{project}/robot/{args['robot_id']}", {"disabled": False}, {"disabled": True}, bool(args.get("apply")), {"disabled": False})
        if args.get("apply"):
            client.disable_robot(args["robot_id"], True)
        return preview

    if PROFILE == "tenant" and name in {tool["name"] for tool in HARBOR_TENANT_TOOLS}:
        source_tools = {"github_source_credential_issue", "github_source_credential_revoke", "github_source_credential_audit_list"}
        if name in source_tools:
            source_context = authenticated_tenant_context(identity)
            if source_context["role"] != "admin":
                raise PermissionError("an admin tenant role is required")
            tenant = source_context["tenantRef"]
        else:
            tenant = authenticated_tenant(identity)
        if name == "tenant_human_access_issue":
            require_ready_human_credential(tenant, args["credential_ref"])
            credential_store().get(args["credential_ref"], tenant)
            return {"tenantRef": tenant, "credential": redemption_registry().issue(args["credential_ref"], tenant), "credentialMaterialReturned": False}
        if name == "github_source_credential_audit_list":
            return {"tenantRef": tenant, "items": github_source_audit().list(tenant, int(args.get("limit", 50))), "credentialMaterialReturned": False}
        if name in {"github_source_credential_issue", "github_source_credential_revoke"}:
            repository = args["repository"]
            revision = args["revision"]
            purpose = args["purpose"]
            requested_ttl = int(args.get("requested_ttl_seconds", 600))
            action = "issue" if name.endswith("_issue") else "revoke"
            issuer = github_source_issuer()
            issuer.authorize(tenant, repository)
            plan = {"tenantRef": tenant, "action": action, "repository": repository, "revision": revision,
                    "purpose": purpose}
            if action == "issue":
                plan["requestedTtlSeconds"] = requested_ttl
            if action == "revoke":
                plan["credentialRef"] = args["credential_ref"]
            plan_hash = hashlib.sha256(canonical_json(plan).encode()).hexdigest()
            preview = mutation_preview(
                f"github-source/{tenant}/{repository}",
                None if action == "issue" else {"credentialRef": args["credential_ref"]},
                {"repository": repository, "revision": revision, "purpose": purpose,
                 "requestedTtlSeconds": requested_ttl, "shortLived": True} if action == "issue" else {"revoked": True},
                bool(args.get("apply")),
                "revoke the source authorization" if action == "issue" else "mint a new authorization",
            )
            preview.update({"planHash": plan_hash, "plan": plan})
            if not args.get("apply"):
                return {**preview, "tenantRef": tenant, "credentialMaterialReturned": False}
            if not hmac.compare_digest(str(args.get("plan_hash") or ""), plan_hash):
                raise PermissionError("apply requires the exact source credential plan hash")
            with SOURCE_CREDENTIAL_LOCK:
                audit = github_source_audit()
                replay = audit.replay(tenant, action, args["idempotency_key"], repository, revision, purpose)
                if replay:
                    return {**preview, **replay, "tenantRef": tenant, "auditRef": f"audit://github-source/{replay['operationId']}", "credentialMaterialReturned": False}
                actor = str(identity.get("subject") or "unknown")
                if action == "issue":
                    minted = issuer.mint(tenant, repository, requested_ttl)
                    try:
                        reference = github_source_store().put(
                            tenant, repository, revision, purpose, minted["installationRef"], minted["grantedPermissions"],
                            minted["token"], int(minted["expiresAt"]), now(),
                        )
                    except Exception:
                        issuer.revoke(minted["token"])
                        raise
                    evidence = audit.record(tenant, actor, action, repository, revision, purpose, reference, args["idempotency_key"], int(minted["expiresAt"]))
                    evidence.update({"installationRef": minted["installationRef"], "grantedPermissions": minted["grantedPermissions"]})
                else:
                    reference = args["credential_ref"]
                    material = github_source_store().get(reference, tenant, repository, revision, purpose)
                    issuer.revoke(material["token"])
                    github_source_store().delete(reference, tenant)
                    evidence = audit.record(tenant, actor, action, repository, revision, purpose, reference, args["idempotency_key"], int(material["expiresAt"]))
            return {**preview, **evidence, "tenantRef": tenant, "auditRef": f"audit://github-source/{evidence['operationId']}", "credentialMaterialReturned": False}
        if name.startswith("harbor_build_"):
            if name == "harbor_build_get": return supply_chain_client().get_build(tenant, args["operation_id"])
            if name == "harbor_build_list": return supply_chain_client().list_builds(tenant)
            if name == "harbor_build_cancel":
                preview = mutation_preview(f"build/{tenant}/{args['operation_id']}", {"state": "running"}, {"state": "cancelled"}, bool(args.get("apply")), "restart build")
                if args.get("apply"): preview.update(supply_chain_client().cancel_build(tenant, args["operation_id"]))
                return preview
            # The tenant-scoped broker reference fixes the project. A build-push
            # robot need not have Harbor's separate project-metadata read grant.
            _, project = tenant_client(tenant, args["credential_ref"])
            preview = mutation_preview(f"harbor/{project}/{args['repository']}:{args['tag']}", None, {"sbom": True, "provenance": "mode=max", "sign": args.get("sign", True), "scan": args.get("scan", True)}, bool(args.get("apply")), "cancel build and explicitly delete its artifact")
            if args.get("apply"): preview.update(supply_chain_client().start_build(tenant, project, args, args["idempotency_key"]))
            return preview
        client, project = tenant_client(tenant, args["credential_ref"])
        if name == "harbor_project_get": return {"tenant": tenant, "project": client.project(project)}
        if name == "harbor_repository_list": return {"tenant": tenant, "project": project, "repositories": client.repositories(project)}
        if name == "harbor_artifact_list": return {"tenant": tenant, "project": project, "repository": args["repository"], "artifacts": client.artifacts(project, args["repository"])}
        if name == "harbor_artifact_get": return client.artifact(project, args["repository"], args["reference"])
        if name == "harbor_vulnerability_report_get": return client.vulnerability_report(project, args["repository"], args["reference"])
        if name == "harbor_sbom_get": return client.sbom(project, args["repository"], args["reference"])
        if name == "harbor_accessory_list": return {"accessories": client.accessories(project, args["repository"], args["reference"])}
        if name == "harbor_audit_log_list": return {"events": client.audit_logs(project)}
        target = f"harbor/{project}/{args['repository']}@{args['reference']}"
        if name == "harbor_artifact_scan_start":
            preview = mutation_preview(target, None, {"scan": "requested"}, bool(args.get("apply")), "scan requests are append-only")
            if args.get("apply"): client.scan_artifact(project, args["repository"], args["reference"])
            return preview
        present = name == "harbor_tag_create"
        preview = mutation_preview(f"{target}/tags/{args['tag']}", None if present else {"present": True}, {"present": present}, bool(args.get("apply")), {"present": not present})
        if args.get("apply"):
            (client.create_tag if present else client.delete_tag)(project, args["repository"], args["reference"], args["tag"])
        return preview

    tenant_profiles = {"admin", "tenant", "all"}
    tenant_tool_names = {tool["name"] for tool in TENANT_INFRA_TOOLS + TENANT_BYOC_TOOLS}
    if PROFILE in tenant_profiles and name in tenant_tool_names:
        tenant = authenticated_tenant(identity)
        store = tenant_service_store()
        admin_tools = {"tenant_create", "tenant_list", "tenant_visibility_update", "tenant_delete", "byoc_ssh_enroll"}
        if name in admin_tools | {"byoc_connection_approve"} and (PROFILE != "admin" or tenant != "admin"):
            raise PermissionError("the protected admin tenant is required")
        if name == "tenant_create":
            return store.create_tenant(args["tenant_ref"], args["display_name"], args["identity_ref"])
        if name == "tenant_list":
            return {"tenantRef": tenant, "tenants": tenant_control_request("/v1/tenants", tenant, caller="admin").get("items", [])}
        if name == "tenant_visibility_update":
            return store.set_visibility(args["tenant_ref"], args["visibility"])
        if name == "tenant_delete":
            return store.delete_tenant(args["tenant_ref"])
        if name == "byoc_cluster_register":
            return store.register_cluster(tenant, args["cluster_uid"], args["region_ref"], args["issuer"], args["public_key"], args.get("capabilities") or [])
        if name == "byoc_registration_list":
            target = args.get("tenant_ref") if tenant == "admin" else tenant
            return {"tenantRef": target, "registrations": store.registrations(target)}
        if name == "byoc_connection_list":
            return {"tenantRef": tenant, "connections": store.connections(tenant)}
        if name == "byoc_connection_approve":
            return store.approve_cluster(args["registration_ref"])
        if name == "byoc_ssh_enroll":
            return call_byoc_ssh_enroll(args)
        if name == "byoc_connection_revoke":
            target = args.get("tenant_ref") if tenant == "admin" else tenant
            if target != tenant and tenant != "admin":
                raise PermissionError("cross-tenant connection revoke is forbidden")
            return store.revoke_connection(target, args["connection_ref"], bool(args.get("offline")))
        if name == "service_catalog_list":
            services = tenant_catalog_for_profile(tenant, authenticated_tenant_grants(identity))
            if tenant == "artchais" and any(item["serviceClass"] == "network.among-clusters.v1" for item in services):
                try:
                    tenant_control_request("/v1/services/catalog", tenant)
                except PermissionError:
                    services = [item for item in services if item["serviceClass"] != "network.among-clusters.v1"]
            return {"tenantRef": tenant, "services": services, "pricingIncluded": False}
        if name == "service_instance_plan":
            request_spec = normalized_service_spec(args["spec"])
            require_published_tenant_grant(identity, request_spec.get("serviceClass", ""))
            if request_spec.get("serviceClass") in LIVE_SERVICE_CLASSES:
                if authenticated_tenant_operator(identity) != tenant:
                    raise PermissionError("tenant context changed during authorization")
                return tenant_control_request("/v1/services/plan", tenant, {"name": args["name"], "spec": request_spec})
            require_tenant_service_class(request_spec.get("serviceClass", ""))
            no_live_service_provisioner(request_spec["serviceClass"])
        if name == "service_instance_create":
            request_spec = normalized_service_spec(args["spec"])
            require_published_tenant_grant(identity, request_spec.get("serviceClass", ""))
            if request_spec.get("serviceClass") in LIVE_SERVICE_CLASSES:
                if authenticated_tenant_operator(identity) != tenant:
                    raise PermissionError("tenant context changed during authorization")
                return tenant_control_request("/v1/services", tenant, {"name": args["name"], "spec": request_spec, "idempotencyKey": args["idempotency_key"]})
            require_tenant_service_class(request_spec.get("serviceClass", ""))
            no_live_service_provisioner(request_spec["serviceClass"])
        if name == "service_instance_get":
            if args["resource_ref"].startswith(f"service://{tenant}/"):
                candidate = args["resource_ref"].rsplit("/", 1)[-1]
                try:
                    return tenant_control_request("/v1/services/" + urllib.parse.quote(candidate, safe=""), tenant)
                except ValueError:
                    pass
            return legacy_intent_only(store.get(tenant, args["resource_ref"]))
        if name == "service_instance_list":
            controlled = tenant_control_request("/v1/services", tenant).get("items", [])
            return {"tenantRef": tenant, "instances": [legacy_intent_only(item) for item in store.list(tenant)] + controlled}
        if name in {"service_instance_update", "service_instance_suspend", "service_instance_resume", "service_instance_delete"}:
            authenticated_tenant_operator(identity)
            if args["resource_ref"].startswith(f"service://{tenant}/"):
                candidate = args["resource_ref"].rsplit("/", 1)[-1]
                try:
                    current = tenant_control_request("/v1/services/" + urllib.parse.quote(candidate, safe=""), tenant)
                    if current.get("spec", {}).get("serviceClass") in LIVE_SERVICE_CLASSES:
                        if authenticated_tenant_operator(identity) != tenant:
                            raise PermissionError("tenant context changed during authorization")
                        if name == "service_instance_update":
                            raise ServiceError("provider-backed tenant service parameters are immutable")
                        desired = {"service_instance_suspend": "Suspended", "service_instance_resume": "Ready", "service_instance_delete": "Deleted"}[name]
                        return tenant_control_request("/v1/services/" + urllib.parse.quote(candidate, safe="") + "/lifecycle", tenant, {"desiredState": desired, "idempotencyKey": args["idempotency_key"]})
                except ValueError:
                    pass
            current = store.get(tenant, args["resource_ref"])
            no_live_service_provisioner(current["service_class"])
        if name == "service_binding_create":
            resource_ref = args["resource_ref"]
            if resource_ref.startswith(f"service://{tenant}/"):
                candidate = resource_ref.rsplit("/", 1)[-1]
                try:
                    controlled = tenant_control_request("/v1/services/" + urllib.parse.quote(candidate, safe=""), tenant)
                except ValueError:
                    controlled = None
                spec, status, meta = ((controlled or {}).get(key) or {} for key in ("spec", "status", "metadata"))
                if spec.get("serviceClass") == "registry.harbor.v1":
                    if authenticated_tenant_operator(identity) != tenant:
                        raise PermissionError("tenant context changed during authorization")
                    if args["binding_type"] != "kubernetes:image-pull-secret":
                        raise PermissionError("Harbor provider supports only the published Kubernetes pull-secret binding")
                    parameters = args.get("parameters") or {}
                    if set(parameters) != {"namespace", "secretName"}:
                        raise PermissionError("Harbor pull-secret binding requires namespace and secretName")
                    namespace = valid_kubernetes_name(str(parameters["namespace"]))
                    secret_name = valid_kubernetes_name(str(parameters["secretName"]))
                    owned = tenant_control_request("/v1/namespaces", tenant).get("items", [])
                    ready = set()
                    for item in owned:
                        namespace_spec = item.get("spec", {})
                        if (namespace_spec.get("tenantRef") != tenant
                                or namespace_spec.get("operation") != "EnsurePresent"
                                or item.get("status", {}).get("phase") != "Ready"):
                            continue
                        expires_at = namespace_spec.get("expiresAt")
                        if expires_at:
                            try:
                                if datetime.fromisoformat(expires_at.replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                                    continue
                            except (TypeError, ValueError):
                                continue
                        ready.add(namespace_spec.get("namespaceName"))
                    if namespace not in ready:
                        raise PermissionError("namespace is not a Ready namespace owned by the authenticated tenant")
                    credential_ref = (status.get("access") or {}).get("robotCredentialRef")
                    if (status.get("phase") != "Ready" or not isinstance(credential_ref, str)
                            or not credential_ref.startswith(f"credential://harbor/{tenant}/")):
                        raise PermissionError("Ready tenant Harbor robot credential is required")
                    projected = credential_store().inject_dockerconfig(
                        credential_ref, tenant, namespace, secret_name,
                        urllib.parse.urlparse(HARBOR_URL).netloc,
                    )
                    uid = str(meta.get("uid") or candidate)
                    binding_id = hashlib.sha256(f"{uid}/{namespace}/{secret_name}".encode()).hexdigest()[:32]
                    return {"bindingRef": f"binding://{tenant}/provider/{binding_id}",
                            "resourceRef": resource_ref, "bindingType": args["binding_type"],
                            "namespace": projected["namespace"], "secretName": projected["secret"],
                            "state": "Ready", "source": "credential-broker",
                            "credentialMaterialReturned": False}
                if controlled and spec.get("serviceClass") in LIVE_SERVICE_CLASSES:
                    no_live_service_provisioner(spec["serviceClass"])
            current = store.get(tenant, resource_ref)
            no_live_service_provisioner(current["service_class"])
        if name == "service_binding_list":
            return {"tenantRef": tenant, "bindings": service_bindings(tenant, args.get("resource_ref"))}
        if name == "service_binding_revoke":
            authenticated_tenant_operator(identity)
            return store.revoke_binding(tenant, args["binding_ref"])
        if name == "usage_summary_get":
            return store.usage_summary(tenant, args.get("resource_ref"))
        if name == "usage_events_list":
            return store.usage_events(tenant, args.get("resource_ref"), args.get("limit", 100))
        if name == "operation_get":
            return store.operation(tenant, args["operation_id"])

    if PROFILE in {"orchestra", "all"}:
        if name == "link_execution":
            return {k: args.get(k) for k in ("task_id", "trace_id", "codex_thread_id", "artifact_id")}
        service = args.get("service")
        base = os.getenv(f"{service.upper()}_BASE_URL", "").rstrip("/")
        if not base:
            raise ValueError("service base URL is not configured")
        path = ORCHESTRA_HEALTH_PATHS.get(service, "/healthz") if name == "orchestra_service_status" else args["path"]
        if not path.startswith("/") or ".." in path:
            raise ValueError("invalid service path")
        method = "GET" if name == "orchestra_service_status" else args["method"]
        body = None if name == "orchestra_service_status" else json.dumps(args.get("body")).encode()
        headers = {"Accept": "application/json"}
        token = os.getenv(f"{service.upper()}_API_TOKEN")
        if token:
            if service == "opensandbox":
                headers["OPEN-SANDBOX-API-KEY"] = token
            else:
                headers["Authorization"] = f"Bearer {token}"
        if service == "opensandbox":
            trace_headers = {
                "tenant_ref": "X-RE8CH-Tenant",
                "resource_ref": "X-RE8CH-Resource",
                "tool_resource_ref": "X-RE8CH-Tool-Resource",
                "task_id": "X-RE8CH-Task",
                "trace_id": "X-RE8CH-Trace",
            }
            for field, header in trace_headers.items():
                value = str(args.get(field) or "")
                if value:
                    if len(value) > 253 or "\n" in value or "\r" in value:
                        raise ValueError(f"invalid {field}")
                    headers[header] = value
        request = urllib.request.Request(base + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read(MAX_OUTPUT)
                return {"service": service, "status": response.status, "body": raw.decode(errors="replace")}
        except urllib.error.HTTPError as exc:
            return {"service": service, "status": exc.code, "body": exc.read(MAX_OUTPUT).decode(errors="replace")}
    raise ValueError("tool is not available in this profile")


class Handler(BaseHTTPRequestHandler):
    server_version = "re8ch-ai-operations/0.1"

    def send_json(self, status: int, body: Any, headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers(); self.wfile.write(raw)

    def billing_headers(self) -> dict[str, str]:
        headers = {"Cache-Control": "no-store", "Vary": "Origin"}
        if self.headers.get("Origin") == "https://auth.re8ch.com":
            headers["Access-Control-Allow-Origin"] = "https://auth.re8ch.com"
        return headers

    def do_OPTIONS(self) -> None:
        if PROFILE != "tenant" or urllib.parse.urlparse(self.path).path != "/billing/usage" or self.headers.get("Origin") != "https://auth.re8ch.com":
            self.send_json(403, {"error": "forbidden"}); return
        self.send_response(204)
        for key, value in {**self.billing_headers(), "Access-Control-Allow-Methods": "GET, OPTIONS",
                           "Access-Control-Allow-Headers": "Authorization, X-RE8CH-Tenant",
                           "Access-Control-Max-Age": "600"}.items():
            self.send_header(key, value)
        self.end_headers()

    def redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def send_html(self, status: int, body: str) -> None:
        raw = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def marketplace_login(self, query: dict[str, list[str]]) -> None:
        if PROFILE != "orchestra" or not INSTALL_STATE_HMAC_KEY:
            self.send_json(404, {"error": "not_found"}); return
        plugin = (query.get("plugin") or [""])[0]
        plugins = {"re8ch-cloud-platform-tool", "re8ch-cluster-infra-tool", "re8ch-agent-orchestra-collab"}
        if plugin not in plugins or (query.get("channel") or [""])[0] != "codex":
            self.send_html(400, "<h1>请选择有效的 RE8CH 模块和 Codex 渠道</h1>"); return
        nonce = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(64)
        with INSTALL_STATE_LOCK:
            INSTALL_STATES[nonce] = (verifier, now(), plugin)
            for key, (_, created, _) in list(INSTALL_STATES.items()):
                if now() - created > 600:
                    INSTALL_STATES.pop(key, None)
        challenge = b64url(hashlib.sha256(verifier.encode()).digest())
        issued_at = now()
        query = urllib.parse.urlencode({
            "client_id": INSTALL_CLIENT_ID,
            "redirect_uri": INSTALL_REDIRECT_URI,
            "response_type": "code",
            "scope": "openid profile email groups",
            "state": signed_install_state(nonce, issued_at),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        self.redirect(f"{DEX_AUTH_URL}?{query}")

    def marketplace_callback(self, query: dict[str, list[str]]) -> None:
        state = (query.get("state") or [""])[0]
        code = (query.get("code") or [""])[0]
        nonce = verify_install_state(state)
        with INSTALL_STATE_LOCK:
            saved = INSTALL_STATES.pop(nonce, None) if nonce else None
        if not saved or not code:
            self.send_html(400, "<h1>安装会话无效或已过期</h1>"); return
        verifier, _, plugin = saved
        encoded = urllib.parse.urlencode({
            "grant_type": "authorization_code",
            "client_id": INSTALL_CLIENT_ID,
            "redirect_uri": INSTALL_REDIRECT_URI,
            "code": code,
            "code_verifier": verifier,
        }).encode()
        try:
            request = urllib.request.Request(DEX_TOKEN_URL, data=encoded, headers={"Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(request, timeout=15) as response:
                token = json.load(response)["access_token"]
            identity = dex_identity(token)
        except Exception:
            identity = None
        if not identity:
            self.send_html(403, "<h1>Dex 授权失败</h1>"); return
        install_link = f"codex://plugins/{plugin}"
        marketplace_name = "re8ch-admin-private"
        add_command = f"codex plugin marketplace add {MARKETPLACE_SOURCE}"
        install_command = f"codex plugin add {plugin}@{marketplace_name}"
        upgrade_command = f"codex plugin marketplace upgrade {marketplace_name}"
        commands = "\n".join((add_command, install_command))
        page = f'''<!doctype html><meta charset="utf-8"><title>RE8CH AI Tools</title>
<style>body{{font:16px system-ui;max-width:760px;margin:64px auto;padding:0 24px}}a,button{{display:block;box-sizing:border-box;width:100%;padding:14px;margin:10px 0;border:1px solid #777;border-radius:10px;text-decoration:none;background:transparent;color:inherit;text-align:left;font:inherit;cursor:pointer}}pre{{padding:14px;border-radius:10px;background:#eee;white-space:pre-wrap;word-break:break-all}}.muted{{color:#666}}</style>
<h1>Dex 登录成功</h1><p>账号：{html.escape(str(identity.get("email") or identity.get("sub") or "authorized"))}</p>
<p><strong>Codex 已授权，但插件尚未安装。</strong>Codex URL 只能打开已经注册的 Marketplace 插件页，不能注册远程 Marketplace。</p>
<p>请在终端依次运行以下两条 Codex 标准命令：</p>
<pre id="commands">{html.escape(commands)}</pre>
<button type="button" onclick="navigator.clipboard.writeText(document.getElementById('commands').innerText).then(() => this.innerText='已复制安装命令')">复制安装命令</button>
<p>命令成功后再打开插件详情；此按钮本身不会安装插件：</p>
<p><a href="{html.escape(install_link)}">在 Codex 中打开 {html.escape(plugin)}</a></p>
<p>后续更新：<code>{html.escape(upgrade_command)}</code></p>
<p class="muted">Plugin Management 用于管理已安装/已发现插件，不替代私有 Git Marketplace 注册。</p>
<p>Marketplace source：<code>{html.escape(MARKETPLACE_SOURCE)}</code></p>'''
        self.send_html(200, page)

    def identity(self) -> dict[str, Any] | None:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return None
        token = header[7:]
        if SERVICE_API_TOKEN and hmac.compare_digest(token, SERVICE_API_TOKEN):
            return {"subject": "service:litellm", "groups": sorted(PROFILE_GROUPS.get(PROFILE, set())), "auth_type": "service"}
        if token.startswith("r8x_") and PROFILE != "tenant":
            return vmcp_exchange_identity(token)
        if PROFILE == "tenant":
            identity = supabase_identity(token)
        else:
            identity = registry().authenticate(token) if token.startswith("r8d_") else (supabase_identity(token) or dex_identity(token))
        if identity and PROFILE == "tenant":
            selected = self.headers.get("X-RE8CH-Tenant", "")
            if selected:
                if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", selected):
                    return None
                identity["requested_tenant"] = selected
        return identity

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if PROFILE == "tenant" and parsed.path == "/billing/usage":
            headers = self.billing_headers()
            selected = self.headers.get("X-RE8CH-Tenant", "")
            if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", selected) or selected == "admin":
                self.send_json(400, {"error": "select an organization"}, headers); return
            identity = self.identity()
            if not identity or identity.get("auth_type") != "supabase":
                self.send_json(401, {"error": "unauthorized"}, headers); return
            try:
                tenant = authenticated_tenant(identity)
                params = urllib.parse.parse_qs(parsed.query)
                now = datetime.now(timezone.utc)
                start = datetime.fromisoformat(params["from"][0].replace("Z", "+00:00")) if "from" in params else now - timedelta(days=1)
                end = datetime.fromisoformat(params["to"][0].replace("Z", "+00:00")) if "to" in params else now
                result = tenant_service_store().billing_usage(tenant, start, end)
                self.send_json(200, result, headers)
            except PermissionError:
                self.send_json(403, {"error": "organization access denied"}, headers)
            except (ValueError, KeyError, ServiceError):
                self.send_json(400, {"error": "invalid billing window"}, headers)
            except RuntimeError:
                self.send_json(503, {"error": "tenant authorizer unavailable"}, headers)
            except sqlite3.Error:
                self.send_json(503, {"error": "usage ledger unavailable"}, headers)
            return
        if parsed.path == "/livez":
            self.send_json(200, {"status": "ok", "profile": PROFILE}); return
        if parsed.path in {"/readyz", "/healthz"}:
            ready, checks = readiness()
            self.send_json(200 if ready else 503, {"status": "ready" if ready else "not-ready", "profile": PROFILE, "checks": checks}); return
        if parsed.path == "/credentials/redeem":
            self.send_html(200, '''<!doctype html><meta charset="utf-8"><title>RE8CH Credential Delivery</title>
<style>body{font:16px system-ui;max-width:680px;margin:64px auto;padding:0 24px}button,pre{box-sizing:border-box;width:100%;padding:14px;border:1px solid #777;border-radius:10px}pre{white-space:pre-wrap;word-break:break-all;background:#eee}</style>
<h1>一次性凭据交付</h1><p>凭据只显示一次，页面不会缓存。请确认当前设备可信。</p><button id="redeem">显示凭据</button><pre id="output">尚未兑换</pre>
<script>document.getElementById('redeem').onclick=async()=>{const token=location.hash.slice(1);history.replaceState(null,'',location.pathname);const r=await fetch('/credentials/redeem',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({token})});document.getElementById('output').textContent=r.ok?JSON.stringify(await r.json(),null,2):'凭据无效、已使用或已过期';document.getElementById('redeem').disabled=true}</script>'''); return
        if parsed.path == "/credentials/adopt":
            self.send_html(200, '''<!doctype html><meta charset="utf-8"><title>Adopt Harbor Credential</title>
<style>body{font:16px system-ui;max-width:680px;margin:64px auto;padding:0 24px}input,button,pre{box-sizing:border-box;width:100%;padding:12px;margin:6px 0}pre{white-space:pre-wrap;background:#eee}</style><h1>导入现有 Harbor 登录</h1><p>密码通过本次 HTTPS 请求直接进入 Credential Broker，不进入 MCP 或 AI 上下文。</p><input id="username" autocomplete="username" placeholder="Harbor username"><input id="password" type="password" autocomplete="current-password" placeholder="Harbor password"><button id="adopt">验证并导入</button><pre id="output"></pre><script>document.getElementById('adopt').onclick=async()=>{const token=location.hash.slice(1);history.replaceState(null,'',location.pathname);const username=document.getElementById('username').value,password=document.getElementById('password').value;document.getElementById('password').value='';const r=await fetch('/credentials/adopt',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({token,username,password})});document.getElementById('output').textContent=JSON.stringify(await r.json(),null,2);document.getElementById('adopt').disabled=true}</script>'''); return
        if parsed.path == "/install":
            self.redirect("https://tools.re8ch.com/catalog"); return
        if parsed.path == "/install/authorize":
            self.marketplace_login(urllib.parse.parse_qs(parsed.query)); return
        if parsed.path == "/install/callback":
            self.marketplace_callback(urllib.parse.parse_qs(parsed.query)); return
        if "/.well-known/oauth-protected-resource" in self.path:
            origin = os.getenv("PUBLIC_MCP_URL", f"https://{PROFILE}.tools.re8ch.com/mcp")
            issuer = SUPABASE_ISSUER if PROFILE == "tenant" else "https://auth.re8ch.com"
            scopes = ["openid", "profile", "email", "offline_access"] if PROFILE == "tenant" else ["openid", "profile", "email", "groups", "offline_access"]
            self.send_json(200, {"resource": origin, "authorization_servers": [issuer], "bearer_methods_supported": ["header"], "scopes_supported": scopes}); return
        if parsed.path.endswith("/mcp"):
            self.send_json(405, {"error": "method_not_allowed", "allowed": ["POST"]}, {"Allow": "POST"}); return
        self.send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        request_path = urllib.parse.urlparse(self.path).path
        if request_path == "/internal/usage-events":
            try:
                authenticated = PROFILE == "tenant" and authenticated_usage_collector(self.headers.get("Authorization", ""))
            except (OSError, urllib.error.URLError, ValueError):
                self.send_json(503, {"error": "usage authentication unavailable"}); return
            if not authenticated:
                self.send_json(401, {"error": "unauthorized"}); return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise ValueError("invalid event size")
                event = json.loads(self.rfile.read(length))
                result = tenant_service_store().receive_usage(event)
                self.send_json(200 if result["idempotentReplay"] else 201, result)
            except ServiceError as exc:
                self.send_json(409 if "different content" in str(exc) else 400, {"error": str(exc)})
            except (ValueError, json.JSONDecodeError):
                self.send_json(400, {"error": "invalid UsageEvent"})
            return
        if request_path == "/oauth/token":
            if PROFILE != "tenant":
                self.send_json(404, {"error": "not_found"}); return
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 131072)
                form = urllib.parse.parse_qs(self.rfile.read(length).decode())
                result = exchange_vmcp_subject_token(form)
                self.send_json(200, result, {"Cache-Control": "no-store", "Pragma": "no-cache"}); return
            except ValueError as exc:
                self.send_json(400, {"error": str(exc)}, {"Cache-Control": "no-store"}); return
            except PermissionError as exc:
                self.send_json(401, {"error": str(exc)}, {"Cache-Control": "no-store"}); return
        if request_path == "/credentials/redeem":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 8192)
                payload = json.loads(self.rfile.read(length))
                consumed = redemption_registry().consume(str(payload.get("token") or ""))
                if not consumed:
                    self.send_json(410, {"error": "expired_or_consumed"}, {"Cache-Control": "no-store"}); return
                reference, tenant = consumed
                require_ready_human_credential(tenant, reference)
                material = credential_store().get(reference, tenant)
                provider, _, _ = credential_store().parse_provider_reference(reference)
                service_url = HARBOR_URL if provider == "harbor" else GRAFANA_URL
                self.send_json(200, {"tenant": tenant, "provider": provider, "serviceUrl": service_url, **material}, {"Cache-Control": "no-store", "Pragma": "no-cache"}); return
            except Exception:
                self.send_json(400, {"error": "invalid_redemption"}, {"Cache-Control": "no-store"}); return
        if request_path == "/credentials/adopt":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 16384)
                payload = json.loads(self.rfile.read(length))
                tenant = redemption_registry().consume_adoption(str(payload.get("token") or ""))
                declared = tenant_catalog().get(tenant or "")
                if not tenant or declared is None:
                    self.send_json(410, {"error": "expired_or_consumed"}, {"Cache-Control": "no-store"}); return
                desired = desired_tenant(tenant, declared)
                username, password = str(payload.get("username") or ""), str(payload.get("password") or "")
                if username != desired["username"] or not password:
                    raise PermissionError("credential does not match the declared tenant account")
                client = HarborClient(HARBOR_URL, username, password)
                if desired["project"] not in {project.get("name") for project in client.projects()}:
                    raise PermissionError("credential cannot access the declared tenant project")
                reference = credential_store().put(tenant, desired["project"], "human", {"username": username, "password": password, "project": desired["project"]})
                self.send_json(200, {"tenant": tenant, "credential_ref": reference, "credential_material_returned": False}, {"Cache-Control": "no-store"}); return
            except Exception:
                self.send_json(400, {"error": "adoption_failed"}, {"Cache-Control": "no-store"}); return
        if not self.path.endswith("/mcp"):
            self.send_json(404, {"error": "not_found"}); return
        identity = self.identity()
        if not identity:
            metadata = os.getenv(
                "PUBLIC_RESOURCE_METADATA_URL",
                os.getenv("PUBLIC_ORIGIN", f"https://{PROFILE}.tools.re8ch.com") + "/.well-known/oauth-protected-resource/mcp",
            )
            issuer = SUPABASE_ISSUER if PROFILE == "tenant" else "https://auth.re8ch.com"
            self.send_json(401, {"error": "invalid_token"}, {"WWW-Authenticate": f'Bearer realm="{issuer}", resource_metadata="{metadata}"'}); return
        if not allowed(identity):
            self.send_json(403, {"error": "forbidden"}); return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length))
            method = request.get("method")
            rid = request.get("id")
            if method == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": False}, "resources": {"subscribe": False, "listChanged": False}}, "serverInfo": {"name": f"re8ch-{PROFILE}", "version": "0.2.0"}}
            elif method == "tools/list":
                result = {"tools": tools()}
            elif method == "resources/list":
                result = resources_list(identity, (request.get("params") or {}).get("cursor"))
            elif method == "resources/read":
                result = resources_read(identity, str((request.get("params") or {}).get("uri") or ""))
            elif method == "tools/call":
                params = request.get("params") or {}
                value = call_tool(params.get("name", ""), params.get("arguments") or {}, identity)
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}
            elif method == "notifications/initialized":
                self.send_response(202); self.end_headers(); return
            else:
                self.send_json(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}}); return
            self.send_json(200, {"jsonrpc": "2.0", "id": rid, "result": result})
        except PermissionError as exc:
            self.send_json(403, {"jsonrpc": "2.0", "id": request.get("id"), "error": {"code": -32003, "message": str(exc)}})
        except Exception as exc:
            self.send_json(200, {"jsonrpc": "2.0", "id": request.get("id") if "request" in locals() else None, "error": {"code": -32602, "message": str(exc)}})

    def log_message(self, fmt: str, *args: Any) -> None:
        print(json.dumps({"time": now(), "client": self.client_address[0], "message": fmt % args, "profile": PROFILE}), flush=True)


def main() -> None:
    profiles = {"cloud", "infra", "orchestra", "admin", "tenant", "all"}
    if PROFILE not in profiles:
        raise SystemExit(f"RE8CH_TOOL_PROFILE must be one of: {', '.join(sorted(profiles))}")
    registry()
    ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
