"""One-run Runtime Registry promotion authorization.

The broker stores authorization state only. Provider credentials and exchanged
bearer tokens are deliberately absent from SQLite and audit receipts.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Protocol


ISSUER = "https://token.actions.githubusercontent.com"
AUDIENCE = "https://registry.re8ch.com/promotion-executor"
MAIN_REF = "refs/heads/main"
SOURCE_RE = re.compile(r"^ghcr\.io/[a-z0-9_.-]+/[a-z0-9_.-]+@sha256:[a-f0-9]{64}$")
TARGET_RE = re.compile(
    r"^registry\.re8ch\.com/(?:image/)?[a-z0-9][a-z0-9._-]*/"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*$")
BINDING_RE = re.compile(r"^credential://harbor/([a-z0-9][a-z0-9._-]*)/[a-f0-9]{32}$")
SESSION_RE = re.compile(r"^promotion://([a-f0-9]{32})$")


class Denied(PermissionError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class RegistryTokenProvider(Protocol):
    def exchange(self, *, binding_ref: str, target_repository: str,
                 source_digest: str, ttl_seconds: int) -> dict[str, Any]: ...


@dataclass(frozen=True)
class IdentityPolicy:
    repository: str
    workflow: str
    workflow_sha: str
    environment: str = "production"
    audience: str = AUDIENCE
    approval_path: str = ""

    def authorize(self, identity, request, now):
        if not self.approval_path:
            raise Denied("approval_missing")
        try:
            with open(self.approval_path, encoding="utf-8") as stream:
                grant = json.load(stream)
        except (OSError, ValueError):
            raise Denied("approval_unavailable") from None
        expected = {key: identity[key] for key in ("repository", "workflow", "workflowSha",
                                                    "environment", "actorId", "runId", "runAttempt")}
        expected.update({key: request[key] for key in ("source", "bindingRef", "targetRepository")})
        expected["idempotencyKey"] = f"promotion-run-{identity['runId']}-{identity['runAttempt']}"
        if not isinstance(grant, dict):
            raise Denied("approval_invalid")
        expires = grant.pop("expiresAt", None)
        if grant != expected or request["idempotencyKey"] != expected["idempotencyKey"]:
            raise Denied("approval_mismatch")
        if type(expires) is not int or expires < now + request["ttlSeconds"]:
            raise Denied("approval_expired")

    def verify(self, claims: dict[str, Any]) -> dict[str, str]:
        required = {
            "iss": ISSUER,
            "aud": self.audience,
            "repository": self.repository,
            "ref": MAIN_REF,
            "workflow_ref": f"{self.repository}/{self.workflow}@{MAIN_REF}",
            "workflow_sha": self.workflow_sha,
            "sha": self.workflow_sha,
            "environment": self.environment,
            "event_name": "workflow_dispatch",
            "ref_type": "branch",
            "sub": f"repo:{self.repository}:environment:{self.environment}",
        }
        for name, expected in required.items():
            if not hmac.compare_digest(str(claims.get(name, "")), expected):
                raise Denied("identity_" + name)
        if str(claims.get("repository_owner", "")) != self.repository.split("/", 1)[0]:
            raise Denied("identity_owner")
        if claims.get("job_workflow_ref") not in (None, "", required["workflow_ref"]):
            raise Denied("identity_reusable_workflow")
        if not str(claims.get("actor_id", "")).isdigit():
            raise Denied("identity_actor")
        if not str(claims.get("run_id", "")).isdigit() or not str(claims.get("run_attempt", "")).isdigit():
            raise Denied("identity_run")
        return {
            "repository": self.repository,
            "workflow": required["workflow_ref"],
            "workflowSha": self.workflow_sha,
            "environment": self.environment,
            "actor": str(claims.get("actor", "")),
            "actorId": str(claims["actor_id"]),
            "runId": str(claims["run_id"]),
            "runAttempt": str(claims["run_attempt"]),
        }

def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(_canonical(value)).hexdigest()


def _tenant_from_binding(reference: str) -> str:
    match = BINDING_RE.fullmatch(reference)
    if not match:
        raise Denied("binding_invalid")
    tenant = match.group(1)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,62}", tenant):
        raise Denied("binding_tenant")
    return tenant


def normalize_request(body: dict[str, Any]) -> dict[str, Any]:
    allowed = {"bindingRef", "source", "targetRepository", "idempotencyKey", "ttlSeconds"}
    if set(body) != allowed:
        raise Denied("request_fields")
    source = str(body["source"])
    target = str(body["targetRepository"])
    key = str(body["idempotencyKey"])
    ttl = body["ttlSeconds"]
    if not SOURCE_RE.fullmatch(source):
        raise Denied("source_immutable_digest")
    if not TARGET_RE.fullmatch(target) or ":" in target or "@" in target:
        raise Denied("target_repository")
    if not isinstance(ttl, int) or not 60 <= ttl <= 600:
        raise Denied("ttl")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{16,128}", key):
        raise Denied("idempotency_key")
    binding = str(body["bindingRef"])
    tenant = _tenant_from_binding(binding)
    project = target.removeprefix("registry.re8ch.com/").removeprefix("image/").split("/", 1)[0]
    if tenant != project:
        raise Denied("target_tenant")
    return {
        "tenant": tenant,
        "bindingRef": binding,
        "source": source,
        "sourceDigest": source.rsplit("@", 1)[1],
        "targetRepository": target,
        "idempotencyKey": key,
        "ttlSeconds": ttl,
    }


class PromotionBroker:
    def __init__(self, db: sqlite3.Connection, provider: RegistryTokenProvider,
                 policy: IdentityPolicy, now=time.time):
        self.db, self.provider, self.policy, self.now = db, provider, policy, now
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS sessions(
            id TEXT PRIMARY KEY, tenant TEXT NOT NULL, idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL, plan_hash TEXT NOT NULL, request_json TEXT NOT NULL,
            identity_json TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
            exchange_started_at INTEGER, consumed_at INTEGER, revoked_at INTEGER,
            UNIQUE(tenant,idempotency_key));
          CREATE TABLE IF NOT EXISTS audit(
            sequence INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
            event TEXT NOT NULL, occurred_at INTEGER NOT NULL, receipt_json TEXT NOT NULL);
        """)

    def _decision(self, claims: dict[str, Any], body: dict[str, Any]) -> tuple[dict, dict, str]:
        identity = self.policy.verify(claims)
        request = normalize_request(body)
        self.policy.authorize(identity, request, self.now())
        request_hash = _digest(request)
        plan_hash = _digest({"policyVersion": 1, "identity": identity, "requestHash": request_hash})
        return identity, request, plan_hash

    def plan(self, claims: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        identity, request, plan_hash = self._decision(claims, body)
        return {
            "authorized": True,
            "planHash": plan_hash,
            "policyVersion": 1,
            "tenantRef": request["tenant"],
            "sourceDigest": request["sourceDigest"],
            "targetRepository": request["targetRepository"],
            "runId": identity["runId"],
            "runAttempt": identity["runAttempt"],
            "credentialMaterialReturned": False,
        }
    def apply(self, claims: dict[str, Any], body: dict[str, Any], plan_hash: str) -> dict[str, Any]:
        identity, request, expected = self._decision(claims, body)
        if not hmac.compare_digest(plan_hash, expected):
            raise Denied("plan_hash")
        request_hash = _digest(request)
        existing = self.db.execute(
            "SELECT * FROM sessions WHERE tenant=? AND idempotency_key=?",
            (request["tenant"], request["idempotencyKey"]),
        ).fetchone()
        if existing:
            if not hmac.compare_digest(existing["request_hash"], request_hash) or not hmac.compare_digest(existing["identity_json"], _canonical(identity).decode()):
                raise Denied("idempotency_conflict")
            return self._public(existing, replay=True)
        current = int(self.now())
        session_id = secrets.token_hex(16)
        self.db.execute(
            "INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (session_id, request["tenant"], request["idempotencyKey"], request_hash,
             expected, _canonical(request).decode(), _canonical(identity).decode(), current,
             current + request["ttlSeconds"], None, None, None),
        )
        self._audit(session_id, "authorized", identity, request)
        self.db.commit()
        return self._public(self.db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone())

    def exchange(self, claims: dict[str, Any], session_ref: str) -> dict[str, Any]:
        identity = self.policy.verify(claims)
        match = SESSION_RE.fullmatch(session_ref)
        if not match:
            raise Denied("session_ref")
        row = self.db.execute("SELECT * FROM sessions WHERE id=?", (match.group(1),)).fetchone()
        if not row:
            raise Denied("session_unknown")
        expected_identity = json.loads(row["identity_json"])
        if identity != expected_identity:
            raise Denied("session_identity")
        current = int(self.now())
        if row["revoked_at"] is not None:
            raise Denied("session_revoked")
        if row["exchange_started_at"] is not None or row["consumed_at"] is not None:
            raise Denied("session_replay")
        if current >= row["expires_at"]:
            raise Denied("session_expired")
        request = json.loads(row["request_json"])
        self.policy.authorize(identity, request, self.now())
        reserved = self.db.execute(
            "UPDATE sessions SET exchange_started_at=? WHERE id=? AND exchange_started_at IS NULL AND consumed_at IS NULL AND revoked_at IS NULL",
            (current, row["id"]),
        )
        if reserved.rowcount != 1:
            self.db.rollback()
            raise Denied("session_replay")
        # Commit the reservation before asking the provider. An unknown provider
        # outcome is terminal and must never be replayed into a second token.
        self.db.commit()
        result = self.provider.exchange(
            binding_ref=request["bindingRef"], target_repository=request["targetRepository"],
            source_digest=request["sourceDigest"], ttl_seconds=min(600, row["expires_at"] - current),
        )
        token = result.get("token")
        expires_at = int(result.get("expiresAt", 0))
        if not isinstance(token, str) or len(token) < 16 or not current < expires_at <= row["expires_at"]:
            raise RuntimeError("provider returned an invalid bounded registry session")
        updated = self.db.execute("UPDATE sessions SET consumed_at=? WHERE id=? AND consumed_at IS NULL",
                                  (current, row["id"]))
        if updated.rowcount != 1:
            self.db.rollback()
            raise Denied("session_replay")
        self._audit(row["id"], "consumed", identity, request)
        self.db.commit()
        return {
            "username": "oauth2accesstoken",
            "token": token,
            "expiresAt": expires_at,
            "registry": "registry.re8ch.com",
            "repository": request["targetRepository"],
            "credentialMaterialReturned": True,
            "reusableProviderCredentialReturned": False,
        }

    def revoke(self, claims: dict[str, Any], session_ref: str) -> dict[str, Any]:
        identity = self.policy.verify(claims)
        match = SESSION_RE.fullmatch(session_ref)
        if not match:
            raise Denied("session_ref")
        row = self.db.execute("SELECT * FROM sessions WHERE id=?", (match.group(1),)).fetchone()
        if not row or json.loads(row["identity_json"]) != identity:
            raise Denied("session_identity")
        current = int(self.now())
        self.db.execute("UPDATE sessions SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (current, row["id"]))
        self._audit(row["id"], "revoked", identity, json.loads(row["request_json"]))
        self.db.commit()
        return {"sessionRef": session_ref, "revoked": True, "credentialMaterialReturned": False}

    def _audit(self, session_id: str, event: str, identity: dict, request: dict) -> None:
        receipt = {
            "sessionRef": "promotion://" + session_id,
            "event": event,
            "tenantRef": request["tenant"],
            "bindingRefHash": _digest(request["bindingRef"]),
            "sourceDigest": request["sourceDigest"],
            "targetRepository": request["targetRepository"],
            "runId": identity["runId"],
            "runAttempt": identity["runAttempt"],
            "workflowSha": identity["workflowSha"],
            "policyVersion": 1,
        }
        self.db.execute("INSERT INTO audit(session_id,event,occurred_at,receipt_json) VALUES(?,?,?,?)",
                        (session_id, event, int(self.now()), _canonical(receipt).decode()))

    @staticmethod
    def _public(row: sqlite3.Row, replay: bool = False) -> dict[str, Any]:
        request, identity = json.loads(row["request_json"]), json.loads(row["identity_json"])
        return {
            "sessionRef": "promotion://" + row["id"],
            "planHash": row["plan_hash"],
            "tenantRef": row["tenant"],
            "sourceDigest": request["sourceDigest"],
            "targetRepository": request["targetRepository"],
            "runId": identity["runId"],
            "runAttempt": identity["runAttempt"],
            "expiresAt": row["expires_at"],
            "idempotentReplay": replay,
            "credentialMaterialReturned": False,
        }
