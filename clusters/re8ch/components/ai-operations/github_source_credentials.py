"""Repository-bound, short-lived GitHub source credential issuance.

The public contract returns opaque references only. Installation tokens are sent
directly from GitHub to the Kubernetes Secret broker and are never included in
tool responses, command arguments, logs, or the audit database.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding


GITHUB_API = "https://api.github.com"
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
REFERENCE_RE = re.compile(
    r"^credential://github-source/([a-z0-9][a-z0-9._-]*)/([a-f0-9]{32})$"
)
TENANT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,254}$")


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def github_app_jwt(app_id: str, private_key: str, now: int | None = None) -> str:
    """Create a ten-minute GitHub App JWT without invoking an external process."""
    if not app_id.isdecimal() or "BEGIN" not in private_key:
        raise RuntimeError("GitHub source App is not configured")
    issued = int(time.time() if now is None else now)
    header = _b64url(b'{"alg":"RS256","typ":"JWT"}')
    payload = _b64url(json.dumps(
        {"iat": issued - 30, "exp": issued + 540, "iss": app_id},
        separators=(",", ":"),
    ).encode())
    signing_input = f"{header}.{payload}".encode()
    key = serialization.load_pem_private_key(private_key.encode(), password=None)
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64url(signature)}"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("GitHub redirects are forbidden")


class GitHubSourceIssuer:
    """Mint a read-only token for one reviewed tenant/repository pair."""

    def __init__(
        self,
        app_id: str,
        private_key: str,
        policy: dict[str, Any],
        opener: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.app_id = app_id
        self.private_key = private_key
        self.policy = policy
        self.opener = opener or urllib.request.build_opener(NoRedirect()).open
        self.clock = clock

    def authorize(self, tenant: str, repository: str) -> None:
        if not TENANT_RE.fullmatch(tenant) or not REPOSITORY_RE.fullmatch(repository):
            raise PermissionError("invalid tenant or GitHub repository")
        allowed = (self.policy.get("tenants") or {}).get(tenant) or []
        if repository not in allowed:
            raise PermissionError("repository is not authorized for this tenant")

    def request(
        self,
        method: str,
        path: str,
        token: str,
        body: dict[str, Any] | None = None,
    ) -> Any:
        raw = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        request = urllib.request.Request(
            GITHUB_API + path,
            data=raw,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "re8ch-github-source-credential-broker",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with self.opener(request, timeout=20) as response:
                payload = response.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"GitHub source authorization returned HTTP {exc.code}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError("GitHub source authorization is unavailable") from exc
        return json.loads(payload) if payload else {}

    def mint(self, tenant: str, repository: str, requested_ttl_seconds: int = 600) -> dict[str, Any]:
        self.authorize(tenant, repository)
        now = int(self.clock())
        if requested_ttl_seconds < 60 or requested_ttl_seconds > 600:
            raise ValueError("source credential TTL must be between 60 and 600 seconds")
        app_token = github_app_jwt(self.app_id, self.private_key, now)
        encoded = urllib.parse.quote(repository, safe="/")
        installation = self.request("GET", f"/repos/{encoded}/installation", app_token)
        if str(installation.get("app_id")) != self.app_id or not installation.get("id"):
            raise PermissionError("GitHub source installation does not match the configured App")
        name = repository.split("/", 1)[1]
        result = self.request(
            "POST",
            f"/app/installations/{int(installation['id'])}/access_tokens",
            app_token,
            {"repositories": [name], "permissions": {"contents": "read"}},
        )
        token = str(result.get("token") or "")
        try:
            expires_at = int(datetime.fromisoformat(
                str(result.get("expires_at", "")).replace("Z", "+00:00")
            ).timestamp())
        except (TypeError, ValueError):
            raise RuntimeError("GitHub source authorization returned an invalid expiry") from None
        if not token or expires_at <= now + 30 or expires_at > now + 3600:
            raise PermissionError("GitHub source authorization is not short-lived")
        return {
            "token": token,
            "repository": repository,
            "expiresAt": min(expires_at, now + requested_ttl_seconds),
            "tokenExpiresAt": expires_at,
            "installationRef": f"github-installation://{self.app_id}/{int(installation['id'])}",
            "grantedPermissions": ["contents:read"],
        }

    def revoke(self, token: str) -> None:
        if not token:
            raise PermissionError("GitHub source credential material is unavailable")
        self.request("DELETE", "/installation/token", token)


class GitHubSourceCredentialStore:
    """Write source tokens to the broker namespace and expose opaque refs only."""

    def __init__(
        self,
        namespace: str,
        kubectl: str = "kubectl",
        kubeconfig: str | None = None,
        runner: Callable[..., Any] = subprocess.run,
    ):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", namespace):
            raise ValueError("invalid credential namespace")
        self.namespace = namespace
        self.prefix = [kubectl]
        if kubeconfig:
            self.prefix += ["--kubeconfig", kubeconfig]
        self.runner = runner

    def put(
        self,
        tenant: str,
        repository: str,
        revision: str,
        purpose: str,
        installation_ref: str,
        permissions: list[str],
        token: str,
        expires_at: int,
        now: int,
    ) -> str:
        if not TENANT_RE.fullmatch(tenant) or not REPOSITORY_RE.fullmatch(repository):
            raise ValueError("invalid source credential metadata")
        if not re.fullmatch(r"[a-f0-9]{40}", revision) or purpose != "runtime-image-build":
            raise ValueError("invalid source credential revision or purpose")
        if not re.fullmatch(r"github-installation://[0-9]+/[0-9]+", installation_ref):
            raise ValueError("invalid GitHub installation reference")
        if permissions != ["contents:read"]:
            raise PermissionError("source credential permissions are excessive")
        if not token or expires_at <= now + 30 or expires_at > now + 3600:
            raise PermissionError("source credential is expired or not short-lived")
        credential_id = uuid.uuid4().hex
        manifest = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": f"github-source-{credential_id}",
                "namespace": self.namespace,
                "labels": {
                    "credentials.re8ch.com/provider": "github-source",
                    "credentials.re8ch.com/tenant": tenant,
                    "credentials.re8ch.com/type": "installation-token",
                    "credentials.re8ch.com/purpose": purpose,
                },
                "annotations": {
                    "credentials.re8ch.com/repository": repository,
                    "credentials.re8ch.com/revision": revision,
                    "credentials.re8ch.com/purpose": purpose,
                    "credentials.re8ch.com/installation-ref": installation_ref,
                    "credentials.re8ch.com/granted-permissions": ",".join(permissions),
                    "credentials.re8ch.com/revocation-state": "active",
                    "credentials.re8ch.com/issued-at": str(now),
                    "credentials.re8ch.com/expires-at": str(expires_at),
                },
            },
            "type": "Opaque",
            "stringData": {"token": token},
        }
        process = self.runner(
            self.prefix + ["apply", "--server-side", "--field-manager=github-source-credential-broker", "-f", "-"],
            input=json.dumps(manifest, separators=(",", ":")).encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if process.returncode:
            raise RuntimeError("source credential store write failed")
        return f"credential://github-source/{tenant}/{credential_id}"

    def get(
        self,
        reference: str,
        tenant: str,
        repository: str | None = None,
        revision: str | None = None,
        purpose: str | None = None,
    ) -> dict[str, Any]:
        match = REFERENCE_RE.fullmatch(reference)
        if not match or match.group(1) != tenant:
            raise PermissionError("source credential reference is outside tenant")
        process = self.runner(
            self.prefix + ["--namespace", self.namespace, "get", "secret", f"github-source-{match.group(2)}", "-o", "json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if process.returncode:
            raise KeyError("source credential reference not found")
        secret = json.loads(process.stdout)
        labels = secret.get("metadata", {}).get("labels", {})
        annotations = secret.get("metadata", {}).get("annotations", {})
        if labels.get("credentials.re8ch.com/provider") != "github-source" or labels.get("credentials.re8ch.com/tenant") != tenant:
            raise PermissionError("source credential ownership mismatch")
        bound_repository = annotations.get("credentials.re8ch.com/repository")
        if repository is not None and bound_repository != repository:
            raise PermissionError("source credential repository mismatch")
        if revision is not None and annotations.get("credentials.re8ch.com/revision") != revision:
            raise PermissionError("source credential revision mismatch")
        if purpose is not None and annotations.get("credentials.re8ch.com/purpose") != purpose:
            raise PermissionError("source credential purpose mismatch")
        if annotations.get("credentials.re8ch.com/granted-permissions") != "contents:read":
            raise PermissionError("source credential permissions are excessive")
        data = secret.get("data") or {}
        token = base64.b64decode(data.get("token", ""), validate=True).decode()
        return {
            "token": token,
            "repository": bound_repository,
            "revision": annotations.get("credentials.re8ch.com/revision"),
            "purpose": annotations.get("credentials.re8ch.com/purpose"),
            "installationRef": annotations.get("credentials.re8ch.com/installation-ref"),
            "grantedPermissions": ["contents:read"],
            "expiresAt": int(annotations.get("credentials.re8ch.com/expires-at", "0")),
        }

    def delete(self, reference: str, tenant: str) -> None:
        match = REFERENCE_RE.fullmatch(reference)
        if not match or match.group(1) != tenant:
            raise PermissionError("source credential reference is outside tenant")
        process = self.runner(
            self.prefix + ["--namespace", self.namespace, "delete", "secret", f"github-source-{match.group(2)}", "--ignore-not-found=true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if process.returncode:
            raise RuntimeError("source credential revocation failed")


class SourceCredentialAudit:
    """Persist non-secret issuance/revocation evidence and idempotent outcomes."""

    def __init__(self, path: Path):
        self.path = path
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS github_source_credential_audit (
                operation_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, actor TEXT NOT NULL,
                action TEXT NOT NULL, repository TEXT NOT NULL, revision TEXT NOT NULL,
                purpose TEXT NOT NULL, credential_ref TEXT,
                idempotency_key TEXT NOT NULL, expires_at INTEGER, occurred_at INTEGER NOT NULL,
                UNIQUE(tenant, action, idempotency_key))""")

    def replay(self, tenant: str, action: str, idempotency_key: str, repository: str, revision: str, purpose: str) -> dict[str, Any] | None:
        with sqlite3.connect(self.path) as db:
            row = db.execute(
                "SELECT operation_id,repository,revision,purpose,credential_ref,expires_at,occurred_at FROM github_source_credential_audit WHERE tenant=? AND action=? AND idempotency_key=?",
                (tenant, action, idempotency_key),
            ).fetchone()
        if not row:
            return None
        if (row[1], row[2], row[3]) != (repository, revision, purpose):
            raise PermissionError("idempotency key is already bound to another source plan")
        if action == "issue" and int(row[5] or 0) <= int(time.time()) + 30:
            raise PermissionError("idempotent source authorization is expired; use a new idempotency key")
        return {"operationId": row[0], "repository": row[1], "revision": row[2], "purpose": row[3], "credentialRef": row[4], "expiresAt": row[5], "occurredAt": row[6], "idempotentReplay": True}

    def record(self, tenant: str, actor: str, action: str, repository: str, revision: str, purpose: str, reference: str | None, idempotency_key: str, expires_at: int | None) -> dict[str, Any]:
        operation_id = "op_" + uuid.uuid4().hex
        occurred_at = int(time.time())
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT INTO github_source_credential_audit VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (operation_id, tenant, actor, action, repository, revision, purpose, reference, idempotency_key, expires_at, occurred_at),
            )
        return {"operationId": operation_id, "repository": repository, "revision": revision, "purpose": purpose, "credentialRef": reference, "expiresAt": expires_at, "occurredAt": occurred_at, "idempotentReplay": False}

    def list(self, tenant: str, limit: int = 50) -> list[dict[str, Any]]:
        with sqlite3.connect(self.path) as db:
            rows = db.execute(
                "SELECT operation_id,actor,action,repository,revision,purpose,credential_ref,expires_at,occurred_at FROM github_source_credential_audit WHERE tenant=? ORDER BY occurred_at DESC LIMIT ?",
                (tenant, max(1, min(limit, 100))),
            ).fetchall()
        return [
            {"operationId": row[0], "actor": row[1], "action": row[2], "repository": row[3], "revision": row[4], "purpose": row[5], "credentialRef": row[6], "expiresAt": row[7], "occurredAt": row[8]}
            for row in rows
        ]
