"""In-process Siren delivery. Only the platform custodian constructs a delivery."""
import base64
import hashlib
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

import bounded_writer as writer

TRUST = Path("/var/run/siren-writer/trust")
LEDGER = Path("/var/lib/siren-writer/receipts.sqlite")
WRITER_TOKEN = Path("/var/run/siren-writer/identity/token")


def _decode(value):
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def _claims(token):
    if len(token) > 32768:
        raise ValueError()
    header, body, signature = token.split(".")
    alg = json.loads(_decode(header))
    if alg["alg"] != "RS256" or not isinstance(alg["kid"], str) or "crit" in alg:
        raise ValueError()
    # Only issuer keys installed by the platform. Ignore all token-provided URLs.
    keys = json.loads((TRUST / "github-jwks.json").read_bytes())["keys"]
    key, = [k for k in keys if k.get("kid") == alg["kid"] and k["kty"] == "RSA"
            and k.get("alg", "RS256") == "RS256" and k.get("use", "sig") == "sig"]
    public = rsa.RSAPublicNumbers(int.from_bytes(_decode(key["e"]), "big"),
                                  int.from_bytes(_decode(key["n"]), "big")).public_key()
    public.verify(_decode(signature), (header + "." + body).encode(), padding.PKCS1v15(), hashes.SHA256())
    claims = json.loads(_decode(body))
    if (not all(type(claims[k]) is int for k in ("iat", "exp", "nbf"))
            or claims["nbf"] > time.time() or claims["exp"] - claims["iat"] > 600
            or claims["workflow_sha"] != claims["sha"]
            or not all(re.fullmatch(r"[1-9][0-9]*", claims[k]) for k in ("run_id", "run_attempt"))):
        raise ValueError()
    return claims


def _versions(target, inputs):
    if set(inputs) != {"SIREN_" + key for key in writer.KEYS[target]}:
        raise ValueError()
    if any(type(v) is not bytes or not 0 < len(v) <= 4096 or v.strip() != v or b"\0" in v
           for v in inputs.values()):
        raise ValueError()
    return {name: hashlib.sha256(value).hexdigest() for name, value in inputs.items()}


def approval_request(*, oidc, inputs, target, uid, resource_version, admission_ready, exclusive_identity):
    """Build private unsigned bytes from platform observations. Never log the result."""
    raw = writer.PROFILE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != writer.PROFILE_DIGEST or exclusive_identity is not True:
        raise ValueError()
    trigger = json.loads(raw)["trigger"]
    claims = _claims(oidc)
    now = int(time.time())
    grant = dict(receipt=str(uuid.uuid4()), authority="bounded-cloud-ssa",
                 identity="siren-payment-credential-writer", profile=writer.PROFILE_DIGEST,
                 cluster="re8ch", namespace="payments", target=target, uid=uid,
                 resource_version=resource_version, admission_ready=admission_ready,
                 exclusive_identity=exclusive_identity, revision=claims["sha"],
                 run_id=claims["run_id"], run_attempt=claims["run_attempt"],
                 source=trigger["repository"] + "/" + trigger["environment"],
                 issued=now, expires=min(now + 300, claims["exp"]))
    if not writer._approved(dict(grant, claims=claims), trigger, now):
        raise ValueError()
    grant["versions"] = _versions(target, inputs)
    return json.dumps(grant, sort_keys=True, separators=(",", ":")).encode()


def _spend(receipt):
    # Pre-provisioned durable ledger shared by every attempt, never a per-job file.
    db = sqlite3.connect(LEDGER.as_uri() + "?mode=rw", uri=True, timeout=1)
    try:
        with db:
            db.execute("INSERT INTO spent(receipt) VALUES (?)", (receipt,))
    finally:
        db.close()


class _Custody:
    def __init__(self, signed, signature, oidc, inputs):
        self.signed, self.signature, self.oidc = signed, signature, oidc
        self.inputs = dict(inputs)
        self.spent = None

    def consume(self, receipt_id, profile_digest):
        authority = ed25519.Ed25519PublicKey.from_public_bytes((TRUST / "approval.pub").read_bytes())
        authority.verify(self.signature, self.signed)
        grant = json.loads(self.signed)
        grant["claims"] = _claims(self.oidc)
        trigger = json.loads(writer.PROFILE.read_bytes())["trigger"]
        if (self.spent is not None or str(uuid.UUID(receipt_id)) != receipt_id
                or profile_digest != writer.PROFILE_DIGEST or grant["receipt"] != receipt_id
                or grant["exclusive_identity"] is not True
                or grant["source"] != trigger["repository"] + "/" + trigger["environment"]
                or not all(type(grant[k]) is int for k in ("issued", "expires"))
                or not writer._approved(grant, trigger, time.time())):
            raise ValueError()
        if grant["versions"] != _versions(grant["target"], self.inputs):
            raise ValueError()
        _spend(receipt_id)
        self.spent = receipt_id
        return grant

    def material(self, receipt_id, names):
        if self.spent is None or self.spent != receipt_id or set(names) != set(self.inputs):
            raise ValueError()
        inputs, self.inputs = self.inputs, {}
        return inputs

    def writer_token(self, receipt_id):
        if self.spent is None or self.spent != receipt_id or self.inputs:
            raise ValueError()
        self.spent = None
        token = WRITER_TOKEN.read_text()
        if token == self.oidc:
            raise ValueError()
        return token


def deliver(receipt_id, *, signed, signature, oidc, inputs):
    """Trusted in-memory custody arguments only. Return a redacted status."""
    try:
        return writer.apply_once(_Custody(signed, signature, oidc, inputs), receipt_id)
    except Exception:
        return "rejected"
